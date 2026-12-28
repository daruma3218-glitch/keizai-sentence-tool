"""Separate remote generation from memory-heavy image processing.

Acquire inside the synchronous worker: cancelling an asyncio waiter must not
release memory capacity while its HTTP/Pillow work is still running.
"""
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
import gc
import os
import sys
import threading

import memory_watch

MIB = 1024 * 1024


def memory_limit_bytes():
    for name in ("/sys/fs/cgroup/memory.max",
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            value = int(Path(name).read_text().strip())
            if 0 < value < 1 << 60:
                return value
        except (OSError, ValueError):
            pass
    # Render services should fail conservatively if the cgroup is unavailable.
    return 512 * MIB if os.environ.get("RENDER_SERVICE_ID") else None


def capacity_for(limit):
    if limit is None:
        return 32
    if limit <= 768 * MIB:
        return 1
    if limit <= 1536 * MIB:
        return 2
    if limit <= 3072 * MIB:
        return 4
    return 8


MEMORY_LIMIT = memory_limit_bytes()
IMAGE_CAPACITY = capacity_for(MEMORY_LIMIT)
_slots = threading.BoundedSemaphore(IMAGE_CAPACITY)


def request_capacity():
    # Streaming HTTP responses stay unread until a processing slot is available.
    # Keep the small-service ceiling bounded even if an environment value is wrong.
    ceiling = 4 if MEMORY_LIMIT and MEMORY_LIMIT <= 1536 * MIB else 8
    try:
        return max(1, min(int(os.environ.get("IMAGE_REQUESTS_MAX", "4")), ceiling))
    except ValueError:
        return 4


REQUEST_CAPACITY = request_capacity()
_request_slots = threading.BoundedSemaphore(REQUEST_CAPACITY)
_request_lock = threading.Lock()
_request_activity = {"active": 0, "peak": 0}


def effective_concurrency(requested, provider="gpt-image"):
    capacity = REQUEST_CAPACITY if provider in {"gpt-image", "nanobanana"} else IMAGE_CAPACITY
    return max(1, min(int(requested), capacity))


def generation_status():
    with _request_lock:
        return {"providers": ["gpt-image", "nanobanana"], "parallel_requests": REQUEST_CAPACITY,
                "image_processing": IMAGE_CAPACITY,
                "active_requests": _request_activity["active"],
                "peak_active_requests": _request_activity["peak"]}


@contextmanager
def request_slot():
    # The synchronous HTTP worker owns this slot, including body read and save.
    # An asyncio timeout must not allow another paid request to overtake it.
    with _request_slots:
        with _request_lock:
            _request_activity["active"] += 1
            _request_activity["peak"] = max(_request_activity["peak"], _request_activity["active"])
        try:
            yield
        finally:
            with _request_lock:
                _request_activity["active"] -= 1


def keep_memory_returnable():
    """使い終わった大きなメモリが、その場で OS へ返るようにする。起動の最初（部品の読み込みとスレッドより前）に1回。

    glibc は、大きな塊が1度返されると、次からはその大きさまで手元に残す（境目が最大32MBまで上がる）。手元の
    置き場はスレッドごとに増え、その端に残った空きは release_unused_memory の malloc_trim でも返らない。1章
    （15枚）を作ると約200MBが残り、スタッフが使う日は512MBの97%まで増えていた（本番 2026-12-24。12/25 に
    同じ条件で再現）。境目を既定の128KBに固定し、置き場を2つまでにする。親の処理で呼べば、働く処理にも引き継がれる。
    """
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        mallopt = ctypes.CDLL(None).mallopt
    except (AttributeError, OSError):
        return False
    # malloc.h の番号：M_ARENA_MAX・M_MMAP_THRESHOLD・M_TRIM_THRESHOLD
    return all([mallopt(-8, 2), mallopt(-3, 128 * 1024), mallopt(-1, 128 * 1024)])


def release_unused_memory():
    gc.collect()
    if sys.platform.startswith("linux"):
        # Return freed Pillow/HTTP allocations to the OS between images. No-op
        # on libc implementations without malloc_trim.
        try:
            import ctypes
            ctypes.CDLL(None).malloc_trim(0)
        except (AttributeError, OSError):
            pass


@contextmanager
def image_slot():
    with _slots, memory_watch.phase("image", detail=False):
        try:
            yield
        finally:
            release_unused_memory()


def image_operation(function):
    @wraps(function)
    def bounded(*args, **kwargs):
        with image_slot():
            return function(*args, **kwargs)
    return bounded
