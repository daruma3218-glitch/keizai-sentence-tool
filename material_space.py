"""Measure allocated bytes, not filenames. Only identical, immutable blobs can be linked.
Editable versions are always replaced atomically. Never link a writable inode.
"""
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
import uuid

import material_archive as archive
import material_store as store
import production_history


def allocated(st):
    return st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size


def _stats(folder, seen, groups):
    size = 0
    for base, dirs, files in os.walk(folder, followlinks=False):
        for name in files:
            path = Path(base) / name
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue
            key = st.st_dev, st.st_ino
            if not stat.S_ISREG(st.st_mode) or key in seen:
                continue
            seen.add(key)
            size += allocated(st)
            group = path.relative_to(folder).parts[0]
            groups[group if group in {"images", "material_assets", "material_operations",
                                      "thumbs", "source", "images_recovery_originals"}
                   else ("metadata" if path.suffix == ".json" else "other")] += allocated(st)
    return size


def write_protected(path):
    # Never test by truncating. Root or a storage layer ignoring permissions
    # can still open a 0444 inode for writing, in which case sharing is disabled.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
    except PermissionError:
        return True
    os.close(fd)
    return False


def sealing_available(root):
    if not sys.platform.startswith("linux") or not os.environ.get("RENDER_SERVICE_ID"):
        return False
    try:
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            a, b = Path(tmp)/"a", Path(tmp)/"b"
            a.write_bytes(b"old")
            a.chmod(0o400)
            os.link(a, b)
            if not write_protected(a) or not write_protected(b):
                return False
            from image_files import new_version
            with new_version(a) as f:
                f.write_bytes(b"new")
            return a.read_bytes() == b"new" and b.read_bytes() == b"old" and not a.samefile(b)
    except OSError:
        return False


def seal_pair(module, source, blob, sha, cutoff, writable):
    """Share only sealed versions. Writers use new_version, including rollback.
    Neither path can be written in-place, even if another writer is introduced.
    """
    guard = module._deploy_guard
    with guard.lock:
        if not writable() or not store.LOCK.acquire(blocking=False):
            return False
        try:
            a, b = archive.regular(source), archive.regular(blob)
            if (source.parent.is_symlink() or blob.parent.is_symlink() or
                    a.st_nlink != 1 or b.st_nlink != 1 or a.st_size != b.st_size or
                    a.st_uid != b.st_uid or a.st_uid != os.geteuid() or a.st_gid != b.st_gid or
                    a.st_dev != b.st_dev or a.st_mode != b.st_mode or max(a.st_mtime,b.st_mtime) > cutoff or
                    store.digest(source) != sha or store.digest(blob) != sha):
                return False
            # Keep the original timestamp. The candidate is already immutable by
            # contract and is replaced only with the same verified bytes.
            mode = stat.S_IMODE(a.st_mode) & 0o444
            with source.open("rb") as src:
                if not os.path.samestat(os.fstat(src.fileno()), a):
                    return False
                os.fchmod(src.fileno(), mode)
            try:
                if not write_protected(source) or not archive.unchanged(source, a):
                    return False
                tmp = blob.with_name(".sealed-" + uuid.uuid4().hex)
                try:
                    os.link(source, tmp)
                    if (not tmp.samefile(source) or not write_protected(tmp)
                            or not archive.unchanged(blob, b) or store.digest(tmp) != sha
                            or store.digest(blob) != sha or not writable()):
                        return False
                    os.replace(tmp, blob)
                    return blob.samefile(source) and store.digest(blob) == sha
                finally:
                    tmp.unlink(missing_ok=True)
            finally:
                with source.open("rb") as src:
                    cur = os.fstat(src.fileno())
                    if os.path.samestat(cur, a) and cur.st_nlink == 1:
                        os.fchmod(src.fileno(), stat.S_IMODE(a.st_mode))
        finally:
            store.LOCK.release()


def _inspect(d, stats, known, cutoff, writable, seal=None):
    assets = d / "material_assets"
    if not assets.exists():
        return
    archive.directory(assets)
    lib = store.load_library(d)
    candidates = set()
    for row in lib["candidates"].values():
        for item in row:
            filename = item.get("filename", "")
            if re.fullmatch(r"material_assets/[0-9a-f]{64}\.(png|webp|jpg|jpeg)", filename):
                if filename.split("/")[1].split(".")[0] == item.get("sha256"):
                    candidates.add(filename)
    for name in sorted(candidates):
        blob = d / name
        st = archive.regular(blob)
        if st.st_mtime > cutoff:
            continue
        older = known.setdefault(blob.name, blob)
        if older != blob and st.st_nlink == 1 and not older.samefile(blob) and writable():
            # Neither path is writable by the application. Compare file content and
            # provenance as well as the two SHA-based names before linking.
            if st.st_size <= 40_000_000 and store.digest(blob) == blob.stem == store.digest(older):
                with store.LOCK:
                    if archive.relink(blob, older, blob.stem, cutoff):
                        stats["linked"] += 1
                        stats["shared_bytes"] += allocated(st)
    if not (d / "images").exists():
        return
    images = archive.directory(d / "images")
    for f in sorted(images.iterdir()):
        if f.suffix.lower() not in store.EXTENSIONS or f.is_symlink() or not f.is_file():
            continue
        info = f.lstat()
        if info.st_size > 40_000_000 or info.st_mtime > cutoff or info.st_nlink != 1:
            continue
        digest = store.digest(f)
        rel = "material_assets/" + digest + f.suffix.lower()
        if rel not in candidates:
            continue
        blob = d / rel
        if archive.regular(blob).st_size != info.st_size or store.digest(blob) != digest:
            continue
        stats["original_matches"] += 1
        stats["original_bytes"] += allocated(info)
        if writable() and archive.share_blocks(f, blob, digest, cutoff):
            stats["independent_shares"] += 1
        elif seal and seal(f, blob, digest):
            stats["sealed"] += 1
            stats["sealed_bytes"] += allocated(info)


def scan(module, read_only):
    if read_only() or not module.OUTPUT_DIR.is_dir() or module.OUTPUT_DIR.is_symlink():
        return
    root = module.OUTPUT_DIR
    if os.environ.get("RENDER_SERVICE_ID") and getattr(module, "_deploy_guard", None):
        import material_identity
        print("[space-identity] public=" + material_identity.public(module.OUTPUT_ROOT), flush=True)
    before = shutil.disk_usage(root).free
    groups, stats, known, seen, jobs = Counter(), Counter(), {}, set(), []
    coverage = {}
    cutoff = time.time() - 3600
    safe_replace = sealing_available(root.parent)
    stats["sealed_supported"] = int(safe_replace)

    def writable():
        guard = getattr(module, "_deploy_guard", None)
        return guard is not None and not read_only() and guard.intake_open() and not (
            guard.writes or guard.background or module.studio_operations.running_count())

    for d in sorted(root.iterdir()):
        if read_only():
            return
        if d.is_symlink() or not d.is_dir() or not store.ID.fullmatch(d.name):
            continue
        try:
            amount = _stats(d, seen, groups)
            tag = hashlib.sha256(d.name.encode()).hexdigest()[:12]
            jobs.append((amount, tag, int((d / "material_last_export.json").is_file())))
            if production_history.JOB.fullmatch(d.name):
                ctx = production_history.read(d / "material_context.json", {})
                channel = ctx.get("channel_id", "legacy")
                if channel not in ("russia", "otona", "economy", "success", "china"):
                    channel = "legacy"
                group = coverage.setdefault(channel, Counter())
                group["jobs"] += 1
                group["bytes"] += amount
                group["card"] += int(bool(ctx.get("trello_url")))
                group["linked"] += int(production_history.link_file(d).is_file())
                group["first"] = min(group.get("first", 99999999), int(d.name[:8]))
                group["largest"] = max(group["largest"], amount)
            if (d / "material_library.json").is_file() and not (d / "material_library.json").is_symlink():
                state = root.parent/"material_vault"
                if (production_history.retired(d) or (state/"ready"/d.name).exists() or (state/"cold"/(d.name+".json")).exists()
                        or any((state/"pending").glob(d.name+"-*"))):
                    stats["preserved_snapshots"] += 1
                    continue
                seal = None
                if (safe_replace and writable() and not module._deploy_guard._busy()
                        and (store.read(d/"job.json", {}) or {}).get("status") == "completed"):
                    def seal(src, blob, sha):
                        return seal_pair(module, src, blob, sha, cutoff, writable)
                _inspect(d, stats, known, cutoff, writable, seal)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            stats["skipped"] += 1
    for channel, group in sorted(coverage.items()):
        print(f"[release-coverage] channel={channel} " + " ".join(f"{k}={v}" for k, v in group.items()), flush=True)
    for start in range(0, len(jobs), 20):
        rows = sorted(jobs, reverse=True)[start:start+20]
        print("[space-jobs] " + " ".join(f"{tag}={n}/{flag}" for n, tag, flag in rows), flush=True)
    after = shutil.disk_usage(root).free
    detail = " ".join(f"{k}={v}" for k, v in sorted({**groups, **stats}.items()))
    print(f"[space-audit] jobs={len(jobs)} exports={sum(j[2] for j in jobs)} "
          f"free_before={before} free_after={after} {detail}", flush=True)
    return dict(checked=int(time.time()), jobs=len(jobs), exports=sum(j[2] for j in jobs),
                free_before=before, free_after=after, **stats)
