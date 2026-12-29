"""Rebuild one unsent download in fresh scratch space. No remote upload or new operation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import stat
import tempfile
import threading
import uuid
import zipfile

from flask import session

import channel_access

import io_contract
import io_rescue
import material_review as review
import material_store as store

MIB = 1024 * 1024
_REBUILD = threading.Lock()
HELD = "書き出しを再開できませんでした。内容と空き容量を確認してください。"
CHANGED = "書き出す内容が更新されました。もう一度内容を確認してください。"


def _open(module, d):
    guard = getattr(module, "_deploy_guard", None)
    mode = getattr(module, "_operation_read_only", None)
    return bool(guard and mode and not mode() and guard.intake_open() and not io_rescue.disabled()
                and (not module.APP_PASSWORD or session.get("authenticated"))
                and d.is_dir() and not d.is_symlink() and channel_access.may_job(module, d.name))


def _separate(root):
    return root.stat().st_dev != Path(tempfile.gettempdir()).stat().st_dev


def _scratch(module, kind, size):
    if not 0 < size <= 2 * 1024 * MIB:
        raise ValueError(HELD)
    if kind == "repeat":
        # A new temporary file in the same local area. Never re-open a partial.
        return None
    from material_vault import LOCAL_BUFFER, RECOVERY_RESERVE
    root = Path(module.OUTPUT_ROOT)
    if (kind != "spare" or not module.OUTPUT_IS_PERSISTENT or root.is_symlink()
            or not root.is_dir() or root.resolve() != root.absolute() or not _separate(root)
            or shutil.disk_usage(root).free <= RECOVERY_RESERVE + LOCAL_BUFFER + size):
        raise ValueError(HELD)
    # Anonymous file on Linux, delete-on-close on Windows. No readable path in
    # the served job tree. The preview folder itself is a private mkdtemp.
    return root


def _build_again(build):
    # Even simultaneous staff requests may use only one backup staging area at a time.
    # No healthy request takes this lock and the model is invoked outside it.
    if not _REBUILD.acquire(blocking=False):
        raise ValueError(HELD)
    try:
        return build()
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError(HELD) from error
    finally:
        _REBUILD.release()


def _plan(module, d, scope, error, matches, size, snapshot):
    kind = io_contract.action(error)
    if kind is None:
        raise error

    def inputs():
        if not _open(module, d) or not matches():
            raise ValueError(CHANGED)
        root = _scratch(module, kind, size())
        return io_rescue.facts(ready=True, equal=True, private=True, allowed=True,
                               used=False, published=False, ambiguous=False,
                               separate=root is not None, room=root is not None, temporary=kind == "repeat")

    permit = io_rescue.allow(scope, kind, inputs, operation=uuid.uuid4().hex, snapshot=snapshot)
    if not permit:
        raise ValueError(HELD) from error
    if not _open(module, d) or not matches():
        raise ValueError(CHANGED)
    def location():
        if not _open(module, d) or not matches():
            raise ValueError(CHANGED)
        return _scratch(module, kind, size())

    return location, permit


def _file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
        raise ValueError(HELD)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _zip_inputs(data):
    return [(asset, asset["filename"]) for row in data["rows"] for item in store.row_images(row)
            if (asset := item["asset"])]


def _verify_archive(stream, manifest, memos):
    import csv
    import io

    expected = {}
    notes = []
    for row in manifest["rows"]:
        for item in store.row_images(row):
            asset = item["asset"]
            if asset:
                name = asset["filename"]
                if expected.setdefault(name, asset["sha256"]) != asset["sha256"]:
                    raise ValueError(CHANGED)
            notes.append(str(review.csv_text(memos.get(str(item["number"]), ""))))
    with zipfile.ZipFile(stream) as archive:
        if archive.namelist() != [*expected, "採用素材.csv", "material-handoff.json", "README.txt"]:
            raise ValueError(HELD)
        if json.loads(archive.read("material-handoff.json")) != manifest:
            raise ValueError(CHANGED)
        rows = csv.reader(io.TextIOWrapper(archive.open("採用素材.csv"), encoding="utf-8-sig", newline=""))
        next(rows)
        if [row[9] for row in rows] != notes:
            raise ValueError(CHANGED)
        archive.read("README.txt")
        for name, expected_digest in expected.items():
            actual = hashlib.sha256()
            with archive.open(name) as source:
                while chunk := source.read(MIB):
                    actual.update(chunk)
            if actual.hexdigest() != expected_digest:
                raise ValueError(CHANGED)
    stream.seek(0)


def _verify_workbook(stream, snapshot, count):
    with zipfile.ZipFile(stream) as book:
        files = book.namelist()
        previews = sum(name.startswith("xl/media/") for name in files)
        if (count != len(snapshot[1]) or not count or "xl/worksheets/sheet1.xml" not in files
                or previews != sum(bool(row["path"]) for row in snapshot[1])
                or len(set(files)) != len(files) or book.testzip() is not None):
            raise ValueError(HELD)
    stream.seek(0)


def archive(module, d, data, record, memos, write, read_memos):
    """The old GET is read-only and never requests recovery. Writes to receipts are outside this boundary."""
    assets = _zip_inputs(data) if record else []
    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            path = Path(tmp.name)
        write(d, data, path, record, memos)
        return path, data, None
    except BaseException as error:
        if path is not None:
            path.unlink(missing_ok=True)
        if (not record or not io_contract.action(error) or data.get("source_job_status") != "completed"
                or not data.get("rows")):
            raise
        # write_export rewrites filenames in its in-memory manifest while it
        # streams images. Restore those references before comparing snapshots.
        for asset, filename in assets:
            asset["filename"] = filename

        def load():
            with store.LOCK:
                fresh = store.handoff(d, verify=False)
                fresh["exported_at"] = data["exported_at"]
                if fresh != data or read_memos(d) != memos:
                    raise ValueError(CHANGED)
                return fresh

        def size():
            total = 32 * MIB  # metadata and central directory
            for asset, filename in assets:
                if not asset.get("sha256"):
                    raise ValueError(CHANGED)
                total += _file(store.safe_path(d, filename))[2]
            return total

        cause = OSError(error.errno, "local I/O")
    location, permit = _plan(module, d, "archive", cause, lambda: bool(load()), size, [data, memos])

    def rebuild():
        fresh = load()
        stream = tempfile.TemporaryFile(mode="w+b", dir=location())
        try:
            # The writer checks every image digest against its approved value.
            write(d, fresh, stream, record, memos)
            stream.flush()
            stream.seek(0)
            _verify_archive(stream, fresh, memos)
            if not permit() or not _open(module, d):
                raise ValueError(HELD)
            return stream, fresh, load
        except BaseException:
            stream.close()
            raise

    return _build_again(rebuild)


def _sheet_snapshot(d, comments):
    with store.LOCK:
        revision = store.load_library(d)["revision"]
        snapshot = review.review_rows(d, comments=comments)
        state = store.read(d / "job.json", {}) or {}
    paths = {row["path"] for row in snapshot[1] if row["path"]}
    try:
        identity = {path: _file(path) for path in paths}
    except (OSError, ValueError):
        identity = None  # keep the regular missing-preview fallback, disable replay
    return snapshot, revision, state.get("status"), identity


def workbook(module, d, comments):
    before = _sheet_snapshot(d, comments)
    snapshot, _, status, identity = before

    def matches():
        return (status == "completed" and identity is not None and bool(snapshot[1])
                and _sheet_snapshot(d, comments) == before)

    def build(root, permit=None):
        retry = permit is not None
        stream = tempfile.SpooledTemporaryFile(max_size=2 * MIB, mode="w+b", dir=root)
        try:
            title, count = review.write_workbook(d, stream, comments, snapshot=snapshot,
                                                 scratch=root, strict=retry)
            stream.seek(0)
            if retry:
                _verify_workbook(stream, snapshot, count)
                if not permit() or not _open(module, d) or not matches():
                    raise ValueError(CHANGED)
            return stream, title, count, retry
        except BaseException:
            stream.close()
            raise

    try:
        return build(None)
    except OSError as error:
        # Bound both the temporary PNGs and the final workbook. Re-use no
        # buffers and touch no Google Sheets destination or upload credentials.
        cause = OSError(error.errno, "local I/O")
    binding = [snapshot[0], before[1], comments, [[r["values"], r["sha256"], (identity or {}).get(r["path"])]
                                                 for r in snapshot[1]]]
    location, permit = _plan(module, d, "workbook", cause, matches, lambda: 32 * MIB + len(snapshot[1]) * MIB, binding)
    return _build_again(lambda: build(location(), permit))
