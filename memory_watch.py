"""Worker-local, best-effort memory diagnostics. Never read payloads, paths or user IDs.

Values describe the whole worker / cgroup, not allocations owned by one request.
Log starts before expensive work, since SIGKILL leaves no chance to log its end.
"""
from collections import Counter
from contextlib import contextmanager
from itertools import count
import os
import tempfile
import threading
import time


MIB = 1024 * 1024
_current = None
# Flask endpoint names are code constants, never URLs. Only these names may be logged.
_DETAIL = frozenset("""
    materials.export materials.download materials.review_workbook materials.review_csv
    materials.variant materials.handoff materials.sync materials.select materials.get_library
    materials.library materials.home materials.prepare_citations
    download_zip download_scene_fix_zip download_block_zip start_job api_resume
    api_regenerate api_scene_fix api_scene_fix_revise
""".split())
_QUIET = frozenset("""
    materials.asset materials.progress_image materials.comments materials.update_comment
    materials.candidate_reviews materials.citations materials.generation_board
    studio_operation_status progress_page api_status serve_results
""".split())


def _temp_storage():
    """Report the kind of ZIP scratch storage, never mount names or paths."""
    try:
        target = os.path.realpath(tempfile.gettempdir()).rstrip("/") + "/"
        match, kind = -1, "unknown"
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as mounts:
            for line in mounts:
                before, after = line.split(" - ", 1)
                root = before.split()[4].replace(r"\040", " ").rstrip("/") + "/"
                if target.startswith(root) and len(root) > match:
                    match = len(root)
                    fs = after.split()[0]
                    kind = fs if fs in {"tmpfs", "ramfs", "overlay", "ext4", "xfs", "btrfs"} else "other"
        return kind
    except (OSError, IndexError, ValueError):
        return "unknown"


def _fields(path, keys, scale):
    result = {}
    try:
        with open(path, "rb") as stream:
            for line in stream:
                parts = line.split()
                if len(parts) >= 2 and parts[0] in keys:
                    result[keys[parts[0]]] = int(parts[1]) * scale // MIB
    except (OSError, ValueError):
        pass
    return result


def read_memory():
    values = _fields("/proc/self/status", {b"VmRSS:": "rss", b"VmHWM:": "hwm"}, 1024)
    for root, usage, names in (
        ("/sys/fs/cgroup/", "memory.current",
         {b"anon": "anon", b"file": "file", b"shmem": "shmem", b"inactive_file": "inactive_file"}),
        ("/sys/fs/cgroup/memory/", "memory.usage_in_bytes",
         {b"total_rss": "anon", b"total_cache": "file", b"total_shmem": "shmem",
          b"total_inactive_file": "inactive_file"}),
    ):
        try:
            with open(root + usage, "rb") as stream:
                values["group"] = int(stream.read(64)) // MIB
        except (OSError, ValueError):
            continue
        values.update(_fields(root + "memory.stat", names, 1))
        break
    return values


def _log(event, values, **fields):
    try:
        text = " ".join(f"{name}={value}" for name, value in {**fields, **values}.items())
        print(f"[memory-watch] {event} {text}", flush=True)
    except Exception:
        pass  # A closed log must have no effect on a job.


class Watch:
    def __init__(self, limit):
        self.limit = limit
        self.lock = threading.Lock()
        self.active = {}
        self.ids = count(1)
        self.wake = threading.Event()
        self.last = {}
        self.previous = 0
        self.hwm = 0
        self.last_log = self.last_pressure = 0.0

    def _names(self):
        counts = Counter(row["op"] for row in self.active.values())
        return ",".join(f"{op}:{n}" for op, n in sorted(counts.items())) or "-"

    def _sample(self, now, *, initial=False):
        values = read_memory()
        if not values:
            return
        self.last = values
        for row in self.active.values():
            for name in ("rss", "group"):
                if name in values:
                    key = "peak_" + name
                    row[key] = max(row.get(key, 0), values[name])
        # File cache can fill a cgroup without putting the worker under pressure.
        used = max(values.get("rss", 0), values.get("group", 0) - values.get("inactive_file", 0))
        pressure = self.limit and used >= 0.8 * self.limit
        event = None
        if initial:
            event = "ready"
        elif pressure and (now - self.last_pressure >= 5 or used >= self.previous + 16):
            event = "pressure"
            self.last_pressure = now
        elif (used >= self.previous + 32 or values.get("hwm", 0) >= self.hwm + 32
              or now - self.last_log >= 300):
            event = "sample"
        if event:
            self.last_log = now
            extra = {"temp_fs": _temp_storage()} if initial else {}
            _log(event, values, unit="MiB", limit=self.limit or "-", active=self._names(), **extra)
            self.previous = used
            self.hwm = values.get("hwm", 0)
        else:
            self.previous = min(used, self.previous)

    def begin(self, name, detail, size):
        with self.lock:
            now = time.monotonic()
            if detail:
                self._sample(now)
            ident = next(self.ids)
            row = dict(op=name, seq=ident)
            if type(size) is int and size >= 0:
                row["size_mib"] = size // MIB
            for key in ("rss", "group"):
                if key in self.last:
                    row["start_" + key] = row["peak_" + key] = self.last[key]
            if detail:
                _log("begin", self.last, **row, active=self._names())
            if not self.active:
                self.wake.set()
            self.active[ident] = row
            return ident, now, detail

    def end(self, token):
        ident, start, detail = token
        with self.lock:
            now = time.monotonic()
            elapsed = round((now - start) * 1000)
            try:
                if detail or elapsed >= 500:
                    self._sample(now)
            finally:
                row = self.active.pop(ident)
            if detail or elapsed >= 500 or row.get("peak_rss", 0) - row.get("start_rss", 0) >= 16:
                _log("end", self.last, **row, ms=elapsed, active=self._names())

    def run(self):
        while True:
            try:
                with self.lock:
                    self.wake.clear()
                    self._sample(time.monotonic())
                    delay = 0.1 if self.active else 1.0
            except Exception:
                delay = 1.0
            self.wake.wait(delay)


def start():
    """WorkerRuntime calls once under its per-process startup lock, after fork."""
    global _current
    try:
        from image_memory import MEMORY_LIMIT
        watch = Watch(MEMORY_LIMIT // MIB if MEMORY_LIMIT else None)
        watch._sample(time.monotonic(), initial=True)
        if not watch.last:
            _log("unavailable", {})
            return
        threading.Thread(target=watch.run, name="memory-watch", daemon=True).start()
        _current = watch
    except Exception:
        _log("unavailable", {})


def begin(name, *, detail=True, size=None):
    try:
        watch = _current
        if watch is not None:
            return watch, watch.begin(name, detail, size)
    except Exception:
        pass


def end(handle):
    if handle:
        try:
            watch, token = handle
            watch.end(token)
        except Exception:
            pass


@contextmanager
def phase(name, *, detail=True):
    handle = begin(name, detail=detail)
    try:
        yield
    finally:
        end(handle)


def attach(app):
    from flask import request

    @app.before_request
    def start_memory_measurement():
        if _current is None:
            return
        name = request.endpoint
        if name in (None, "static", "version", "login"):
            return
        detail = name in _DETAIL
        if not detail and name not in _QUIET:
            name = "other.read" if request.method in ("GET", "HEAD") else "other.write"
        request.environ["studio.memory"] = begin(name, detail=detail)

    @app.teardown_request
    def end_memory_measurement(error):
        end(request.environ.pop("studio.memory", None))
