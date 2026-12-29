"""Lossless storage for large, completed material operation receipts only.

One JSON path per operation is also the duplicate-submission guard. Keep that
path and a readable 'done' header, including during a rolling format change.
The gzip member contains the entire original UTF-8 file, including whitespace.
"""
import base64
import gzip
import json
import os
import shutil
import stat
import tempfile
import time
import zlib
from pathlib import Path

FORMAT = "variant-json-gzip-v1"
MIN_SIZE = 64 * 1024
MAX_SIZE = 8 * 1024 * 1024


def _completed(record, op_id):
    result = record.get("result")
    return (record.get("id") == op_id and record.get("kind") == "variant"
            and record.get("status") == "done" and isinstance(result, dict)
            and result.get("status") == 200 and isinstance(result.get("body"), dict))


def _expand(header, op_id):
    if (header.get("format") != FORMAT or header.get("id") != op_id
            or header.get("status") != "done" or header.get("kind") != "variant"
            or not isinstance(header.get("data"), str) or len(header["data"]) > MAX_SIZE):
        raise ValueError("Invalid operation header")
    # A limit on the compressed bytes alone does not bound decompression.
    stream = zlib.decompressobj(wbits=31)
    raw = stream.decompress(base64.b64decode(header["data"], validate=True), MAX_SIZE + 1)
    if len(raw) > MAX_SIZE or not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise ValueError("Invalid operation gzip member")
    return raw


def read(raw, op_id):
    record = json.loads(raw)
    if not isinstance(record, dict):
        raise ValueError("Invalid operation record")
    if "format" in record:
        record = json.loads(_expand(record, op_id))
        if not isinstance(record, dict) or not _completed(record, op_id):
            raise ValueError("Invalid compressed operation")
    return record


def pack(raw, record, op_id, *, level=1):
    if not MIN_SIZE <= len(raw) <= MAX_SIZE or not _completed(record, op_id):
        return None
    compressed = gzip.compress(raw, compresslevel=level, mtime=0)
    header = {"format": FORMAT, "id": op_id, "kind": "variant", "status": "done",
              "data": base64.b64encode(compressed).decode("ascii")}
    packed = json.dumps(header, separators=(",", ":")).encode("ascii")
    return packed if len(packed) < len(raw) else None


def write_verified(temp, packed, original, op_id):
    with temp.open("wb") as target:
        target.write(packed)
        target.flush()
        os.fsync(target.fileno())
    saved = temp.read_bytes()
    if saved != packed or _expand(json.loads(saved), op_id) != original:
        raise ValueError("Operation verification failed")


def _identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
            st.st_mode, st.st_nlink, st.st_uid, st.st_gid)


def _pack_receipt(raw, path, pressure):
    record = json.loads(raw)
    if not isinstance(record, dict):
        return None
    original = raw
    if "format" in record:
        if not pressure or set(record) != {"format", "id", "kind", "status", "data"}:
            return None
        original = _expand(record, path.stem)
        record = json.loads(original)
        if not isinstance(record, dict):
            return None
    packed = pack(original, record, path.stem, level=6 if pressure else 1)
    return (original, packed) if packed else None


def _compact_one(path, read_only, lock, busy, *, pressure=False, expected=None):
    old = path.lstat()
    if expected is not None and _identity(old) != expected:
        return None
    if (not stat.S_ISREG(old.st_mode) or old.st_nlink != 1
            or not MIN_SIZE <= old.st_size <= MAX_SIZE):
        return None
    raw = path.read_bytes()
    candidate = _pack_receipt(raw, path, pressure)
    if not candidate:
        return None
    original, packed = candidate
    if pressure and (len(packed) + 4096 >= len(raw)
                     or len(packed) + 4096 > shutil.disk_usage(path.parent).free):
        return None
    # Stage one file on the same disk. Nothing in output/ is opened or changed.
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as f:
        temp = Path(f.name)
    try:
        current = temp.stat()
        if (current.st_uid, current.st_gid) != (old.st_uid, old.st_gid):
            return None
        write_verified(temp, packed, original, path.stem)
        os.chmod(temp, stat.S_IMODE(old.st_mode))
        os.utime(temp, ns=(old.st_atime_ns, old.st_mtime_ns))
        # Compression and disk verification never hold the request queue lock.
        # The deploy guard takes its own lock before checking running_count().
        # Check it outside the queue lock. This POST is a counted write until
        # acceptance finishes, so deployment cannot cross the final rename.
        if pressure and read_only():
            return None
        with lock:
            if (busy(path.stem) or (not pressure and read_only()) or path.parent.is_symlink()
                    or _identity(path.lstat()) != _identity(old)):
                return None
            os.replace(temp, path)
        return len(raw), len(packed)
    finally:
        temp.unlink(missing_ok=True)


def _pressure_order(folder, valid_id, read_only, start, free, *, exclude=None):
    # 空き容量がほとんどない時、大きな控えを圧縮しても仮置き先に入らないことがある。
    # 小さいものを先に試し、空きが戻ったら大きいものを優先。読むのはこの段階では名前と属性のみ。
    candidates = []
    limit = 512 if exclude is None else 1024
    for pos, path in enumerate(folder.glob("*.json")):
        if pos >= limit or time.monotonic() - start > 0.35 or read_only() or folder.is_symlink():
            break
        if exclude is not None and path in exclude:
            continue
        if not valid_id.fullmatch(path.stem):
            continue
        try:
            st = path.lstat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and MIN_SIZE <= st.st_size <= MAX_SIZE:
            candidates.append((st.st_size, path))
    candidates.sort(key=lambda x: x[0])
    previous = free
    for i in range(min(64, len(candidates))):
        # 大きい控えの仮置きができず空きが増えない時にも小さいものに切り替える。
        tiny = free < 1024 * 1024
        small = (tiny and i < 4) or (i % 2 == 1 and (tiny or free <= previous))
        yield candidates.pop(0 if small else -1)[1]
        previous, free = free, shutil.disk_usage(folder).free


def recover_space(folder, valid_id, read_only, lock, busy, required, visited=None):
    """Before any generation only. Preserve the original ID, bytes and two-day expiry.

    Work is confined to existing completed receipts. Never delete or edit media,
    submissions, pending receipts, library data, archives or project state.
    """
    if read_only() or folder.is_symlink() or not folder.is_dir():
        return 0
    start = time.monotonic()
    free = shutil.disk_usage(folder).free
    if free >= required:
        return 0
    saved = 0
    for path in _pressure_order(folder, valid_id, read_only, start, free):
        if (time.monotonic() - start > 1.5
                or read_only() or folder.is_symlink() or shutil.disk_usage(folder).free >= required):
            break
        if visited is not None:
            visited.add(path)
        try:
            sizes = _compact_one(path, read_only, lock, busy, pressure=True)
            if sizes:
                saved += sizes[0] - sizes[1]
        except (OSError, ValueError, zlib.error, RecursionError):
            continue
    return saved


def additional_targets(folder, valid_id, read_only, lock, busy, required, visited):
    """Find a bounded second page, pinning only successful receipts with real savings."""
    if read_only() or folder.is_symlink() or not folder.is_dir():
        return {}
    start = time.monotonic()
    targets = {}
    free = shutil.disk_usage(folder).free
    if free >= required:
        return {}
    projected = free
    for path in _pressure_order(folder, valid_id, read_only, start, free, exclude=visited):
        if time.monotonic() - start > 0.75 or len(targets) >= 32 or read_only() or folder.is_symlink():
            break
        try:
            with lock:
                if busy(path.stem):
                    continue
                old = path.lstat()
            if (not stat.S_ISREG(old.st_mode) or old.st_nlink != 1
                    or not MIN_SIZE <= old.st_size <= MAX_SIZE):
                continue
            raw = path.read_bytes()
            candidate = _pack_receipt(raw, path, pressure=True)
            if (candidate and len(candidate[1]) + 4096 < min(len(raw), projected)
                    and _identity(old) == _identity(path.lstat())):
                targets[path] = _identity(old)
                # Plan small-to-large. Each actual write still checks real available space.
                projected += len(raw) - len(candidate[1])
                if projected >= required:
                    break
        except (OSError, ValueError, zlib.error, RecursionError):
            continue
    return targets


def additional_current(targets, lock, busy):
    with lock:
        return bool(targets) and all(not busy(p.stem) and not p.parent.is_symlink()
                                     and _identity(p.lstat()) == identity for p, identity in targets.items())


def recover_additional(targets, read_only, lock, busy, required):
    start = time.monotonic()
    saved = 0
    for path, identity in targets.items():
        if (time.monotonic() - start > 1.5 or read_only() or path.parent.is_symlink()
                or shutil.disk_usage(path.parent).free >= required):
            break
        if not additional_current({path: identity}, lock, busy):
            break
        sizes = _compact_one(path, read_only, lock, busy, pressure=True, expected=identity)
        if sizes:
            saved += sizes[0] - sizes[1]
    return saved


def compact_existing(folder, valid_id, read_only, lock, busy):
    """One pass per active worker. Keep the original expiry and skip uncertain files."""
    if read_only() or folder.is_symlink() or not folder.is_dir():
        return
    before = shutil.disk_usage(folder).free
    count = old = new = errors = 0
    for path in sorted(folder.glob("*.json")):
        if read_only() or folder.is_symlink():
            break
        if not valid_id.fullmatch(path.stem):
            continue
        try:
            sizes = _compact_one(path, read_only, lock, busy)
            if sizes:
                count += 1
                old += sizes[0]
                new += sizes[1]
        except FileNotFoundError:
            continue  # Normal expiry can run concurrently.
        except (OSError, ValueError, zlib.error, RecursionError):
            errors += 1
    after = shutil.disk_usage(folder).free
    print(f"[operation-storage] verified={count} original_bytes={old} packed_bytes={new} "
          f"free_before={before} free_after={after} errors={errors}", flush=True)
