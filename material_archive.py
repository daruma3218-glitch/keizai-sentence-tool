"""Accept a short-lived, signed restore proof on the existing private worker heartbeat.

No remote fetch, shell, or arbitrary path. Keep every UI path. The only replaceable
files are finished, unshared scratch copies identical to an archived, selected blob.
"""
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
import struct
import sys
import threading
import time
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import material_store as store

PUBLIC = Ed25519PublicKey.from_public_bytes(bytes.fromhex("54ca42f8965c06ba4563f54f33ac2cbc389324e5c3326b324aedf1b58a669cdc"))
_LOCK = threading.Lock()
_seen = {}
DAY = 86400
MAX_AGE = 6 * 3600


def verify(packet, now):
    if not isinstance(packet, str) or len(packet) > 1400:
        raise ValueError("packet")
    block = base64.b64decode(packet, validate=True)
    PUBLIC.verify(block[:64], block[64:])
    p = json.loads(block[64:])
    if (p["purpose"] != "material-dedup-v1" or
            not re.fullmatch(r"\d{8}_\d{6}_[0-9a-f]{6}", p["job"]) or
            not re.fullmatch(r"[a-zA-Z0-9]{8}", p["card"]) or
            not re.fullmatch(r"[a-zA-Z0-9_-]{11}", p["video"]) or
            p["channel"] not in ("otona", "economy", "russia") or
            not all(re.fullmatch("[a-f0-9]{64}", p[k]) for k in ("assets", "selection", "archive")) or
            type(p["revision"]) is not int or type(p["published"]) is not int or type(p["checked"]) is not int
            or not 0 < p["published"] <= p["checked"] - 30 * DAY or not 0 <= now - p["checked"] < MAX_AGE):
        raise ValueError("invalid or expired")
    return p


def regular(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        raise ValueError("file")
    return st


def directory(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ValueError("directory")
    return path


def unchanged(path, old):
    cur = regular(path)
    return (os.path.samestat(cur, old) and cur.st_size == old.st_size
            and cur.st_mtime_ns == old.st_mtime_ns and cur.st_nlink == old.st_nlink)


def relink(path, blob, digest, cutoff):
    a, b = regular(path), regular(blob)
    fields = ("st_dev", "st_mode", "st_uid", "st_gid", "st_size")
    if (a.st_nlink != 1 or path.samefile(blob) or max(a.st_mtime, b.st_mtime) > cutoff
            or any(getattr(a, f) != getattr(b, f) for f in fields)
            or store.digest(path) != digest or store.digest(blob) != digest):
        return False
    tmp = path.with_name(".verified-" + uuid.uuid4().hex)
    os.link(blob, tmp)
    try:
        if (not unchanged(path, a) or not os.path.samestat(regular(tmp), b) or not tmp.samefile(blob)
                or store.digest(tmp) != digest or store.digest(path) != digest or not unchanged(path, a)):
            raise ValueError("changed")
        os.replace(tmp, path)
        if not path.samefile(blob) or store.digest(path) != digest:
            raise ValueError("link")
        return True
    finally:
        tmp.unlink(missing_ok=True)


def share_blocks(source, blob, digest, cutoff):
    # Unlike immutable operation scratch, an original may be re-edited later.
    # Linux FIDEDUPERANGE compares atomically and preserves two independent files.
    # Never fall back to a hardlink, truncate, or unlink on unsupported filesystems.
    if sys.platform != "linux" or not source.exists() or source.is_symlink():
        return False
    import fcntl
    a, b = regular(source), regular(blob)
    if (source.samefile(blob) or a.st_size != b.st_size or a.st_dev != b.st_dev or
            max(a.st_mtime, b.st_mtime) > cutoff or store.digest(source) != digest):
        return False
    size = a.st_size // 4096 * 4096
    if not size:
        return False
    try:
        with blob.open("rb") as src, source.open("r+b") as dst:
            if not os.path.samestat(os.fstat(src.fileno()), b) or not os.path.samestat(os.fstat(dst.fileno()), a):
                return False
            request = bytearray(struct.pack("=QQHHIqQQiI", 0, size, 1, 0, 0, dst.fileno(), 0, 0, 0, 0))
            fcntl.ioctl(src.fileno(), 0xC0189436, request, True)
            amount, status = struct.unpack_from("=Qi", request, 40)
    except OSError:
        return False
    return status == 0 and amount > 0 and store.digest(source) == digest


def same_project(data, proof):
    ctx = data["context"]
    if ctx.get("trello_url"):
        return (ctx["project_id"] == "trello-" + proof["card"]
                and ctx["trello_url"] == "https://trello.com/c/" + proof["card"])
    # Legacy standalone job. No metadata changes. The PC must have verified a
    # unique, card-bound final draft, then checked the same text from R2.
    text = re.sub(r"\s+", "", "".join(r["sentence"] for r in data["rows"]))
    return (bool(re.fullmatch("ms-[0-9a-f]{32}", ctx["project_id"])) and len(text) >= 500
            and proof.get("script") == hashlib.sha256(text.encode()).hexdigest())


def compact(root, proof, now):
    import material_routes
    job = proof["job"]
    d = directory(directory(Path(root)) / job)
    ops = d / "material_operations"
    if now - proof["checked"] >= MAX_AGE or any(k[0] == job for k in material_routes.ACTIVE):
        return 0
    if ops.exists():
        directory(ops)
    assets = directory(d / "material_assets")
    for name in ("job.json", "material_context.json", "material_library.json", "rows_progress.json"):
        if regular(d / name).st_mtime > proof["published"]:
            return 0
    data = store.handoff(d)
    ctx = data["context"]
    if (ctx["job_id"] != job or not same_project(data, proof)
            or ctx["channel_id"] != proof["channel"] or data["material_revision"] != proof["revision"]
            or data["selection_hash"] != proof["selection"] or not data["ready_for_editing"]
            or data["review_comments"]["open"] != 0 or data["missing"]
            or any(x["status"] not in ("completed", "failed") for x in data["operations"])):
        return 0
    selected = {}
    for row in data["rows"]:
        if row["display"] == "image":
            for item in store.row_images(row):
                asset = item["asset"]
                digest = asset["sha256"]
                ext = Path(asset["filename"]).suffix
                if (not re.fullmatch("[0-9a-f]{64}", digest) or ext not in store.EXTENSIONS
                        or asset["filename"] != "material_assets/" + digest + ext):
                    return 0
                selected.setdefault(str(row["no"]), {})[digest] = assets / (digest + ext)
    values = sorted(h for group in selected.values() for h in group)
    if not values or hashlib.sha256("".join(values).encode()).hexdigest() != proof["assets"]:
        return 0
    count = 0
    for row in store.source_rows(d):
        name = row.get("filename") or row.get("web_local_file")
        group = selected.get(str(row["no"]), {})
        if not group or not name or Path(name).name != name or name in (".", ".."):
            continue
        image = directory(d / "images") / name
        if image.is_symlink() or not image.is_file() or image.suffix.lower() not in store.EXTENSIONS:
            continue
        digest = store.digest(image)
        if digest in group and share_blocks(image, group[digest], digest, proof["published"]):
            count += 1
    if not ops.exists():
        return count
    for op in data["operations"]:
        request = op["request_id"]
        choices = selected.get(str(op.get("no")), {})
        if (not choices or not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", request)
                or op["status"] != "completed" or not op.get("finished_at") or not (ops / request).exists()):
            continue
        for path in directory(ops / request).iterdir():
            if path.suffix.lower() not in store.EXTENSIONS or path.name.startswith("."):
                continue
            st = regular(path)
            if st.st_nlink != 1 or st.st_size > 40_000_000 or st.st_mtime > proof["published"]:
                continue
            digest = store.digest(path)
            if digest in choices and relink(path, choices[digest], digest, proof["published"]):
                count += 1
    return count


def _run(packet):
    try:
        import app
        import studio_operations
        import material_vault
        if material_vault.current is not None:
            material_vault.current.accept(packet)
            _seen[packet] = time.time()
            return
        if os.environ.get("RENDER_SERVICE_ID"):
            return
        proof = verify(packet, time.time())
        # One worker owns the existing write locks. Never wait for an editing operation.
        with studio_operations._LOCK:
            if studio_operations._RUNNING or not store.LOCK.acquire(blocking=False):
                return
            try:
                if time.time() - proof["checked"] >= MAX_AGE or studio_operations._UNSAVED:
                    return
                n = compact(app.OUTPUT_DIR, proof, time.time())
                logging.info("Verified archive %s: %d equivalent file pairs processed", proof["archive"][:16], n)
                _seen[packet] = time.time()
            finally:
                store.LOCK.release()
    except Exception as exc:
        logging.warning("Studio archive skipped: %s", type(exc).__name__)
    finally:
        _LOCK.release()


def offer(packet):
    if not isinstance(packet, str) or len(packet) > 1400 or not _LOCK.acquire(blocking=False):
        return
    try:
        for item in list(_seen):
            if time.time() - _seen[item] > MAX_AGE:
                del _seen[item]
        if packet in _seen or len(_seen) >= 32:
            _LOCK.release()
            return
        threading.Thread(target=_run, args=(packet,), daemon=True, name="archive-dedup").start()
    except Exception:
        _LOCK.release()
        raise
