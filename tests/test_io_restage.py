"""Recover only disposable files prior to publishing. All faults and the model round-trip are local."""
import errno
import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as appmod
import io_contract
import io_rescue
import material_restage as stage
import material_review as review
import material_routes as routes
import material_store as store
import material_vault as vault
import operation_storage as storage
import studio_operations as ops
from test_materials import choose, make_job, studio
from test_studio_operations import legacy_receipt, large_receipt

URL = "/api/material-jobs/sample/"
HEAD = {"X-Material-CSRF": "offline-token"}


@pytest.fixture
def allowed(monkeypatch):
    calls = []

    def ask(scope, kind, check, **bindings):
        assert bindings["operation"] and bindings["snapshot"]
        assert not store.LOCK._is_owned()
        assert not ops._PRESSURE.locked()
        calls.append((scope, kind))
        return io_contract.decision(kind, check()) and (lambda: True)

    monkeypatch.setattr(appmod, "_deploy_guard", SimpleNamespace(intake_open=lambda: True), raising=False)
    monkeypatch.setattr(appmod, "_operation_read_only", lambda: False, raising=False)
    monkeypatch.setattr(appmod, "OUTPUT_IS_PERSISTENT", True)
    monkeypatch.setattr(stage, "_separate", lambda root: True)
    monkeypatch.setattr(stage.shutil, "disk_usage", lambda root: SimpleNamespace(free=5_000_000_000, total=10_000_000_000))
    monkeypatch.setattr(io_rescue, "allow", ask)
    monkeypatch.setattr(io_rescue, "_stats", dict(requests=0, accepted=0, recovered=0, held=0))
    monkeypatch.setattr(ops, "_LAST_ATTEMPT", {})
    return calls


def sample(studio):
    client, headers, root = studio
    d, _, image = make_job(root)
    choose(d, image)
    lib = store.load_library(d)
    store.selection_change(d, {"revision": lib["revision"], "no": 1, "action": "flag", "note": "数字を確認"})
    snapshot = store.handoff(d)
    payload = {"revision": snapshot["material_revision"], "selection_hash": snapshot["selection_hash"]}
    return d, client, payload


def contents(d):
    return {p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}


@pytest.mark.parametrize("failure,kind", [(errno.ENOSPC, "spare"), (errno.EAGAIN, "repeat")])
def test_rebuild_zip_from_original_selection_no_partial_response(studio, monkeypatch, allowed, failure, kind):
    d, client, payload = sample(studio)
    original, calls, captured = routes.write_export, [], []
    before = contents(d)

    def fail_after_manifest(*args):
        calls.append(args[2])
        original(*args)
        if len(calls) == 1:
            raise OSError(failure, "simulated")

    def capture(folder, data, stream, record):
        assert record and folder == d and not data["ready_for_editing"]
        captured.append(vault.zip_map(stream, data))

    monkeypatch.setattr(routes, "write_export", fail_after_manifest)
    monkeypatch.setattr(vault, "capture_export", capture)
    result = client.post(URL + "export", json=payload, headers=HEAD)
    assert result.status_code == 200
    raw = result.data
    result.close()
    assert len(raw) == result.content_length
    assert len(calls) == 2 and not calls[0].exists() and calls[1].closed
    assert allowed == [("archive", kind)] and io_rescue.status()["recovered"] == 1
    assert len(captured) == 1 and captured[0]["zip_sha"] == hashlib.sha256(raw).hexdigest()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        exported = json.loads(archive.read("material-handoff.json"))
        assert exported["selection_hash"] == payload["selection_hash"] and not exported["ready_for_editing"]
        assert "数字を確認" in archive.read("採用素材.csv").decode("utf-8-sig")
        adopted = exported["rows"][0]["asset"]
        assert hashlib.sha256(archive.read(adopted["filename"])).hexdigest() == adopted["sha256"]
    current = contents(d)
    receipt = json.loads(current.pop(Path("material_last_export.json")))
    assert receipt["revision"] == payload["revision"] and current == before


@pytest.mark.parametrize("failure,kind", [(errno.ENOSPC, "spare"), (errno.EBUSY, "repeat")])
def test_rebuild_review_book_keeps_cells_and_previews(studio, monkeypatch, allowed, failure, kind):
    d, client, payload = sample(studio)
    before = contents(d)
    original, calls = review.write_workbook, []

    def check():
        response = client.post(URL + "review.xlsx", headers=HEAD)
        assert response.status_code == 200
        book = load_workbook(io.BytesIO(response.data))
        data = list(book.active.values), len(book.active._images)
        response.close()
        book.close()
        return data

    expected = check()
    assert expected[1] == 2

    def interrupted(folder, stream, *args, **kwargs):
        calls.append((stream, kwargs.get("scratch")))
        if len(calls) == 1:
            stream.write(b"partial")
            raise OSError(failure, "scratch")
        return original(folder, stream, *args, **kwargs)

    monkeypatch.setattr(review, "write_workbook", interrupted)
    assert check() == expected
    assert len(calls) == 2 and all(f.closed for f, _ in calls)
    assert calls[1][1] == (appmod.OUTPUT_ROOT if kind == "spare" else None)
    assert not list(appmod.OUTPUT_ROOT.glob("review-preview-*"))
    assert contents(d) == before
    assert allowed == [("workbook", kind)] and io_rescue.status()["recovered"] == 1


@pytest.mark.parametrize("route", ["export", "review.xlsx"])
@pytest.mark.parametrize("case", ["changed", "closed", "readonly", "same_disk", "no_space", "reject", "changed_after"])
def test_no_stale_download_or_receipt(studio, monkeypatch, allowed, route, case):
    d, client, payload = sample(studio)
    calls = []
    owner, attr = (routes, "write_export") if route == "export" else (review, "write_workbook")
    original = getattr(owner, attr)
    if case == "same_disk":
        monkeypatch.setattr(stage, "_separate", lambda root: False)
    if case == "no_space":
        monkeypatch.setattr(stage.shutil, "disk_usage", lambda root: SimpleNamespace(free=2_130_000_000, total=10_000_000_000))
    if case == "closed":
        appmod._deploy_guard.intake_open = lambda: False
    if case == "readonly":
        monkeypatch.setattr(appmod, "_operation_read_only", lambda: True)
    if case == "reject":
        monkeypatch.setattr(io_rescue, "allow", lambda *args, **kwargs: False)

    def fail(*args, **kwargs):
        calls.append(1)
        if (len(calls) == 1 and case == "changed") or (len(calls) == 2 and case == "changed_after"):
            store.selection_change(d, {"revision": payload["revision"], "no": 1, "action": "unflag"})
        if len(calls) == 1:
            raise OSError(errno.ENOSPC, "simulated")
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, attr, fail)
    result = client.post(URL + route, json=payload, headers=HEAD)
    assert result.status_code == 409 and "simulated" not in result.get_data(as_text=True)
    assert len(calls) == (2 if case == "changed_after" else 1)
    assert not (d / "material_last_export.json").exists()
    assert io_rescue.status()["recovered"] == 0


@pytest.mark.parametrize("scope", ["archive","workbook"])
@pytest.mark.parametrize("case", ["again", "corrupt", "revoke", "no_access", "overlap"])
def test_second_failure_unusable_file_or_revocation_cannot_commit(studio, monkeypatch, allowed, scope, case):
    d, client, payload = sample(studio)
    owner, name, route = ((routes, "write_export", "export") if scope == "archive"
                          else (review, "write_workbook", "review.xlsx"))
    original, calls = getattr(owner, name), []

    def fail(*args, **kwargs):
        calls.append(1)
        stream = args[2] if scope == "archive" else args[1]
        if len(calls) == 1 or case == "again":
            raise OSError(errno.ENOSPC, "full")
        result = original(*args, **kwargs)
        if case == "corrupt":
            stream.truncate(8)
        if case == "no_access":
            monkeypatch.setattr(stage.channel_access, "may_job", lambda *a: False)
        if case == "revoke":
            monkeypatch.setenv("STUDIO_IO_DISABLED","1")
        return result

    monkeypatch.setattr(owner, name, fail)
    if case == "overlap":
        with stage._REBUILD:
            result = client.post(URL + route, json=payload, headers=HEAD)
    else:
        result = client.post(URL + route, json=payload, headers=HEAD)
    assert len(calls) == (1 if case == "overlap" else 2) and len(allowed) == 1
    assert result.status_code == 409 and io_rescue.status()["recovered"] == 0
    assert not (d / "material_last_export.json").exists()



def test_no_replay_after_receipt_or_on_legacy_get(studio, monkeypatch, allowed):
    d, client, payload = sample(studio)
    original = store.save

    def uncertain(path, data):
        if Path(path).name == "material_last_export.json":
            raise OSError(errno.ETIMEDOUT, "receipt")
        return original(path, data)

    monkeypatch.setattr(store, "save", uncertain)
    with pytest.raises(OSError, match="receipt"):
        client.post(URL + "export", json=payload, headers=HEAD)

    def fail(*args):
        raise OSError(errno.EAGAIN, "legacy")

    monkeypatch.setattr(routes, "write_export", fail)
    with pytest.raises(OSError, match="legacy"):
        client.get("/materials/jobs/sample/download")
    assert not allowed


@pytest.mark.parametrize("free,kind,small", [(428*1024,"generate",1), (28*1024,"upload",3),
                                             (28*1024,"upload",1)])
def test_tiny_space_when_all_useful_receipts_are_beyond_page_one(studio, monkeypatch, allowed, free, kind, small):
    from test_pressure_resume import test_tiny_space_try_small_first_and_check_all_bytes as exercise
    client, _, root = studio
    old = Path.glob
    tiny = legacy_receipt({"id": "not-complete-sample"})
    def later(folder, pattern, **kwargs):
        all_paths = old(folder, pattern, **kwargs)
        if folder == tiny.parent and pattern == "*.json":
            return iter([tiny] * 512 + list(all_paths))
        return all_paths
    monkeypatch.setattr(Path, "glob", later)
    exercise((client, root), monkeypatch, free, kind, small)
    assert allowed == [("capacity","scan")]
    assert io_rescue.status()["recovered"] == int(kind == "generate" or small == 3)



def pressure_fixture(studio, monkeypatch):
    _, _, root = studio
    target = legacy_receipt(large_receipt("later-candidate-123456"))
    original = target.read_bytes()
    assert len(original) >= storage.MIN_SIZE
    folder = target.parent
    # Pin the order to put the usable record beyond the existing 512-entry scan.
    # Keep file bodies on disk and exercise the actual read, fsync and replace.
    tiny = legacy_receipt({"id": "ineligible-receipt-12"})
    partial = legacy_receipt(dict(large_receipt("uncompleted-receipt-1"), status="running"))
    invalid = legacy_receipt(dict(large_receipt("ineligible-receipt-11"), kind="other"))
    other = {p: p.read_bytes() for p in (tiny, partial, invalid)}
    paths = [tiny] * 512 + [partial, invalid, target]
    original_glob = Path.glob
    monkeypatch.setattr(Path, "glob", lambda p, pat, **kw: iter(paths) if p == folder and pat == "*.json"
                        else original_glob(p, pat, **kw))
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda p: SimpleNamespace(
        free=store.MIN_VARIANT_FREE - 8192 + len(original) - target.stat().st_size, total=10_000_000_000))
    return root, target, original, other


def test_later_verified_receipt_only_full_byte_recovery(studio, monkeypatch, allowed):
    root, target, original, other = pressure_fixture(studio, monkeypatch)
    before = target.stat()
    assert store.storage_status(root)["level"] == "full"
    assert ops.ready_after_pressure(appmod)
    assert store.storage_status(root)["level"] == "low"
    assert allowed == [("capacity", "scan")] and io_rescue.status()["recovered"] == 1
    assert storage._expand(json.loads(target.read_bytes()), target.stem) == original
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    assert all(path.read_bytes() == raw for path, raw in other.items())
    assert ops.ready_after_pressure(appmod) and len(allowed) == 1


@pytest.mark.parametrize("reason", ["closed", "read_only", "busy", "active", "changed", "changed_after", "denied"])
def test_pressure_held_if_unproven(studio, monkeypatch, allowed, reason):
    root, target, original, other = pressure_fixture(studio, monkeypatch)
    if reason == "active":
        monkeypatch.setattr(ops, "_RUNNING", {target.stem: "variant"})
    later = json.dumps(dict(json.loads(original), status="running")).encode()

    def review_check(scope, kind, check, **bindings):
        assert reason != "active" and check()["complete"]
        if reason == "changed":
            target.write_bytes(later)
        if reason == "closed":
            appmod._deploy_guard.intake_open = lambda: False
        if reason == "read_only":
            monkeypatch.setattr(appmod, "_operation_read_only", lambda: True)
        if reason == "busy":
            monkeypatch.setattr(ops, "_UNSAVED", {target.stem: {}})
        return reason != "denied" and (lambda: True)

    if reason == "changed_after":
        write = storage.write_verified

        def swap(*args):
            write(*args)
            target.write_bytes(later)
        monkeypatch.setattr(storage, "write_verified", swap)
    monkeypatch.setattr(io_rescue, "allow", review_check)
    assert not ops.ready_after_pressure(appmod)
    assert target.read_bytes() == (later if reason.startswith("changed") else original)
    assert all(path.read_bytes() == raw for path, raw in other.items())
    assert io_rescue.status()["recovered"] == 0
    assert not list(target.parent.glob("*.tmp"))
