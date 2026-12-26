"""Near-zero disk, verified upload replay and restart admission. No external requests."""
import errno
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest
from werkzeug.datastructures import FileStorage

from test_studio_operations import (studio, appmod, store, material_routes, ops, storage, generator, async_headers,
                                    wait, large_receipt, legacy_receipt, pressure_setup)
from test_materials import make_job, choose
from test_keep_going_20261223 import isolated, _job, _follow_up, deploy_guard, restart_followup


URL = "/api/material-jobs/sample/variant"
HEADERS = {"X-Material-CSRF": "offline-token"}


def upload(client, key, data, asynchronous=False):
    headers = async_headers("pressure-operation-1", **HEADERS) if asynchronous else HEADERS
    response = client.post(URL, data={"request_id": key, "no": "1", "revision": "2", "kind": "upload",
                                      "image": (io.BytesIO(data), "example.jpeg")}, headers=headers)
    if not asynchronous:
        return response.status_code
    assert response.status_code == 202
    return wait(client, "pressure-operation-1")[1]["result"]["status"]


def jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (32, 18), "orange").save(buf, format="JPEG")
    return buf.getvalue()


@pytest.mark.parametrize("failure", ["partial", "snapshot", "receipt", "spooled"])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_save_received_jpeg_once_after_full(studio, monkeypatch, failure, asynchronous):
    client, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    receipt, raw = pressure_setup(root, monkeypatch, 65_500_000)
    # The disk was fine at admission. Emulate a second task consuming free space during the upload.
    measure = storage.shutil.disk_usage
    points = []
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda p: measure(p) if points else
                        SimpleNamespace(free=80_000_000, total=10_000_000_000))
    monkeypatch.setattr(generator, "run_parallel_generation", lambda **kw: pytest.fail("paid dispatch"))
    save, snapshot, commit = FileStorage.save, store.snapshot, store.commit_library

    def upload_or_fail(source, target):
        if not points and failure in ("partial", "spooled"):
            points.append("upload")
            Path(target).write_bytes(source.stream.read(18))
            raise OSError(errno.ENOSPC, "disk full")
        return save(source, target)

    def snapshot_or_fail(*args, **kwargs):
        if not points and failure == "snapshot":
            points.append("snapshot")
            raise OSError(errno.ENOSPC, "disk full")
        return snapshot(*args, **kwargs)

    def commit_or_fail(folder, lib, action, detail):
        if not points and failure == "receipt" and action == "operation_completed":
            points.append("receipt")
            raise OSError(errno.ENOSPC, "disk full")
        return commit(folder, lib, action, detail)

    monkeypatch.setattr(FileStorage, "save", upload_or_fail)
    monkeypatch.setattr(store, "snapshot", snapshot_or_fail)
    monkeypatch.setattr(store, "commit_library", commit_or_fail)
    data = jpeg()
    if failure == "spooled":
        # 600 KiB of valid JPEG comment segments, larger than Werkzeug's default spool limit.
        data = data[:2] + (bytes.fromhex("ff fe f0 02") + b"a" * 61440) * 10 + data[2:]
    assert upload(client, "sameinput", data, asynchronous) == 200
    assert upload(client, "sameinput", data, asynchronous) == 200
    assert len(points) == 1 and storage._expand(json.loads(receipt.read_bytes()), receipt.stem) == raw
    lib = store.load_library(d)
    assert len(lib["requests"]) == 1 and lib["requests"]["sameinput"]["status"] == "completed"
    assert len(lib["candidates"]["1"]) == 2 and lib["selections"]["1"] == original["id"]
    assert len([i for i in lib["history"] if i["action"] == "operation_completed"]) == 1
    files = list(d.rglob("*.jpeg"))
    assert len(files) == 1 and files[0].read_bytes() == data
    assert store.digest(d / original["filename"]) == original["sha256"]
    assert not material_routes.ACTIVE and not list(d.glob(".variant-*"))


@pytest.mark.parametrize("mode", ["changed", "closed", "always_full", "damaged", "foreign"])
def test_no_blind_repetition_or_publishing_foreign_copy(studio, monkeypatch, mode):
    client, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    pressure_setup(root, monkeypatch, 75_000_000)
    attempts = []

    def write_once(source, target):
        attempts.append("attempt")
        if mode in ("changed", "foreign"):
            lib = store.load_library(d)
            lib["requests"]["sameinput"]["status"] = "cancelled"
            if mode == "foreign":
                lib["requests"]["sameinput"].update(status="completed", operation_id="other", created_images=1)
            store.commit_library(d, lib, "cancelled")
        if mode == "closed":
            appmod._deploy_guard.intake_open = lambda: False
        if mode == "damaged" and len(attempts) == 2:
            Path(target).write_bytes((d / original["filename"]).read_bytes())
            return
        raise OSError(errno.ENOSPC, "simulated")

    monkeypatch.setattr(FileStorage, "save", write_once)
    assert upload(client, "sameinput", jpeg()) in (400, 409, 507)
    assert len(attempts) == (2 if mode in ("always_full", "damaged") else 1)
    lib = store.load_library(d)
    assert lib["requests"]["sameinput"]["status"] == {"changed": "cancelled", "foreign": "completed"}.get(mode, "failed")
    assert lib["candidates"]["1"] == [original]
    assert not list(d.glob(".variant-*")) and not material_routes.ACTIVE


@pytest.mark.parametrize("free,kind,scratch", [(428 * 1024, "generate", 1), (28 * 1024, "upload", 3),
                                             (28 * 1024, "upload", 1)])
def test_tiny_space_try_small_first_and_check_all_bytes(studio, monkeypatch, free, kind, scratch):
    # Enough completed receipts is a condition, not an assertion about the original incidents.
    # Separate the byte budget from the real build host's CPU speed. Deadline is tested below.
    monkeypatch.setattr(storage, "time", SimpleNamespace(monotonic=lambda: 0))
    client, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    monkeypatch.setattr(appmod, "_deploy_guard", SimpleNamespace(intake_open=lambda: True), raising=False)
    monkeypatch.setattr(appmod, "_operation_read_only", lambda: False, raising=False)
    monkeypatch.setattr(ops, "_LAST_ATTEMPT", {})
    checks = {}
    for index in range(13):
        record = large_receipt(f"previous-receipt-{index:02d}")
        record["result"]["body"]["rows"] = "a" * (6 * 1024 * 1024)
        record["result"]["body"]["other"] = [str(i * 731123) for i in range(25000)]
        path = legacy_receipt(record)
        checks[path] = hashlib.sha256(path.read_bytes()).digest()
    for index in range(scratch):
        small = legacy_receipt(large_receipt(f"smallest-done-receipt-{index}"))
        checks[small] = hashlib.sha256(small.read_bytes()).digest()

    def size():
        return sum(p.stat().st_size for p in checks)

    initial = size()
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda p: SimpleNamespace(
        free=free + initial - size(), total=10_000_000_000))
    saved, order = storage.write_verified, []

    def limited(temp, packed, raw, op_id):
        if len(packed) > storage.shutil.disk_usage(root).free:
            raise OSError(errno.ENOSPC, "not enough space for a temporary file")
        order.append(op_id)
        return saved(temp, packed, raw, op_id)

    monkeypatch.setattr(storage, "write_verified", limited)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "fixture")
    calls = []

    def generate(**kw):
        calls.append(1)
        assert store.storage_status(root)["level"] != "full"
        (kw["output_dir"] / "two.png").write_bytes((d / original["filename"]).read_bytes())
        return [{"success": True, "filename": "two.png"}]

    monkeypatch.setattr(generator, "run_parallel_generation", generate)
    fits = free > 200000 or scratch >= 3
    for _ in range(2):
        if kind == "upload":
            assert upload(client, "tinyrequest", jpeg()) == (200 if fits else 507)
        else:
            assert client.post(URL, data={"request_id": "tinyrequest", "no": "1",
                                           "revision": "2", "kind": kind}, headers=HEADERS).status_code == 200
    assert len(calls) == (1 if kind == "generate" else 0)
    assert order[0].startswith("smallest-done-receipt-")
    assert (storage.shutil.disk_usage(root).free >= store.MIN_VARIANT_FREE) is fits
    if not fits:
        assert not store.load_library(d)["requests"] and not list(d.rglob("*.jpeg"))
    print("tiny", free, storage.shutil.disk_usage(root).free, len(order), len(calls))
    for path, fingerprint in checks.items():
        raw = path.read_bytes()
        if path.stem in order:
            raw = storage._expand(json.loads(raw), path.stem)
        assert hashlib.sha256(raw).digest() == fingerprint


@pytest.mark.parametrize("expired", [True, False])
def test_full_disk_deadline_stops_before_next_file(studio, monkeypatch, expired):
    _, root = studio
    files = [legacy_receipt(large_receipt(f"deadline-receipt-{i}")) for i in range(2)]
    originals = {p: p.read_bytes() for p in files}
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda p: SimpleNamespace(free=28 * 1024))
    processed = []
    compact = storage._compact_one

    def record(path, *args, **kwargs):
        result = compact(path, *args, **kwargs)
        assert result
        processed.append(path)
        return result

    monkeypatch.setattr(storage, "_compact_one", record)
    monkeypatch.setattr(storage, "time", SimpleNamespace(monotonic=lambda: 1.6 if expired and processed else 0))
    assert storage.recover_space(files[0].parent, ops.OPERATION_ID, lambda: False, ops._LOCK,
                                 lambda k: False, store.MIN_VARIANT_FREE) > 0
    assert len(processed) == (1 if expired else 2)
    for path in files:
        raw = path.read_bytes()
        if path in processed:
            raw = storage._expand(json.loads(raw), path.stem)
        assert raw == originals[path]


def test_automatic_resume_recovers_space_and_does_not_notify_on_success(isolated, monkeypatch):
    job = "20261223_100000_run001"
    _job(isolated, job)
    deploy_guard.interrupt_orphaned_jobs(isolated)
    path, raw = pressure_setup(isolated.parent, monkeypatch, 65_500_000)
    assert not restart_followup.coming_soon(appmod, appmod._get_job_state(job))
    assert path.read_bytes() == raw
    started, sent, done = _follow_up(monkeypatch)
    assert started == [(job, True)] and not sent and done == [(job, "resumed")]
    assert storage._expand(json.loads(path.read_bytes()), path.stem) == raw
    assert _follow_up(monkeypatch) == ([], [], [])


@pytest.mark.parametrize("change", [{"cancel_requested_at": "stop"}, {"auto_resumed_at": "once"},
                                     {"recovery_last_update": "changed"}, {"restart_followed_up": "already"},
                                     {"message": "描き直し完了"}, {"status": "completed"}])
def test_stop_or_replacement_during_wait(isolated, monkeypatch, change):
    job = "20261223_100000_run001"
    _job(isolated, job)
    deploy_guard.interrupt_orphaned_jobs(isolated)
    monkeypatch.setattr(restart_followup, "_wait_for_redraw", lambda *a: appmod._set_job_state(job, **change))
    started, sent, done = _follow_up(monkeypatch)
    latest = appmod._get_job_state(job)
    assert not started
    if "cancel_requested_at" in change:
        assert not sent and done == [(job, "cancelled")] and latest["status"] == "cancelled"
    elif "restart_followed_up" in change or "status" in change:
        assert not sent and not done and latest.get("restart_followed_up") == change.get("restart_followed_up")
    else:
        assert len(sent) == len(done) == 1 and "変わりました" in sent[0][1] and latest["restart_followed_up"]
    assert _follow_up(monkeypatch) == ([], [], [])


@pytest.mark.parametrize("free", [28 * 1024, 1_200_000])
def test_bypass_four_running_receipts_and_reach_smaller_completed_one(studio, monkeypatch, free):
    client, root = studio
    first = []
    for index in range(4):
        record = large_receipt(f"running-pressure-{index}")
        record["status"] = "running"
        first.append(legacy_receipt(record))
    originals = [p.read_bytes() for p in first]
    record = large_receipt("small-enough-for-pressure")
    record["result"]["body"]["other"] = "b" * 2000
    eligible = legacy_receipt(record)
    before = eligible.read_bytes()
    for index in range(65):
        record = large_receipt(f"other-pressure-{index}")
        record["result"]["body"]["other"] = "b" * 4000
        record["status"] = "running"
        legacy_receipt(record)
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda p: SimpleNamespace(free=free))
    saved = storage.recover_space(eligible.parent, ops.OPERATION_ID, lambda: False, ops._LOCK,
                                  lambda k: False, store.MIN_VARIANT_FREE)
    assert saved > 0 and storage._expand(json.loads(eligible.read_bytes()), eligible.stem) == before
    assert [p.read_bytes() for p in first] == originals


def test_failed_thread_is_not_a_successful_resume(isolated, monkeypatch):
    job = "20261223_100000_run001"
    _job(isolated, job)
    deploy_guard.interrupt_orphaned_jobs(isolated)

    def fail(self):
        raise RuntimeError("test")

    monkeypatch.setattr(appmod.threading.Thread, "start", fail)
    started, sent, done = _follow_up(monkeypatch)
    assert not started and len(sent) == len(done) == 1
    assert "再開を開始できません" in sent[0][1] and done[0][1] != "resumed"
    assert _follow_up(monkeypatch) == ([], [], [])


def test_enospc_after_generation_never_runs_generator_twice(studio, monkeypatch):
    client, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    pressure_setup(root, monkeypatch, 75_000_000)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "fixture")
    calls = []

    def generate(**kw):
        calls.append(1)
        (kw["output_dir"] / "two.png").write_bytes((d / original["filename"]).read_bytes())
        return [{"success": True, "filename": "two.png"}]

    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "simulated")

    monkeypatch.setattr(generator, "run_parallel_generation", generate)
    monkeypatch.setattr(store, "snapshot", fail)
    for _ in range(2):
        code = client.post(URL, data={"request_id": "paidinput", "no": "1",
                                      "revision": "2", "kind": "generate"}, headers=HEADERS).status_code
        assert code in (400, 409, 500, 507)
    assert calls == [1] and store.load_library(d)["requests"]["paidinput"]["status"] == "failed"
