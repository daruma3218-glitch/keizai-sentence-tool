"""Measure allocated bytes, not filenames. Only identical, immutable blobs can be linked.
Originals use the kernel's independent-file deduplication or stay independent.
"""
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import time

import material_archive as archive
import material_store as store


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


def _inspect(d, stats, known, cutoff, writable):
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


def scan(module, read_only):
    if read_only() or not module.OUTPUT_DIR.is_dir() or module.OUTPUT_DIR.is_symlink():
        return
    root = module.OUTPUT_DIR
    if os.environ.get("RENDER_SERVICE_ID") and getattr(module, "_deploy_guard", None):
        import material_identity
        print("[space-identity] public=" + material_identity.public(module.OUTPUT_ROOT), flush=True)
    before = shutil.disk_usage(root).free
    groups, stats, known, seen, jobs = Counter(), Counter(), {}, set(), []
    cutoff = time.time() - 3600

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
            if (d / "material_library.json").is_file() and not (d / "material_library.json").is_symlink():
                _inspect(d, stats, known, cutoff, writable)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            stats["skipped"] += 1
    for start in range(0, len(jobs), 20):
        rows = sorted(jobs, reverse=True)[start:start+20]
        print("[space-jobs] " + " ".join(f"{tag}={n}/{flag}" for n, tag, flag in rows), flush=True)
    after = shutil.disk_usage(root).free
    detail = " ".join(f"{k}={v}" for k, v in sorted({**groups, **stats}.items()))
    print(f"[space-audit] jobs={len(jobs)} exports={sum(j[2] for j in jobs)} "
          f"free_before={before} free_after={after} {detail}", flush=True)
