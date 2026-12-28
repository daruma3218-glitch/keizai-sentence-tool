"""Offline round trip, including the actual staff HTTP handler."""
import base64
import gzip
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import material_archive
import material_identity
import material_peer as peer
import material_store as store
import material_vault as vault
from test_materials import studio, make_job, choose

JOB = "20260801_121314_abcdef"


@pytest.fixture()
def setup(studio, monkeypatch):
    client, headers, root = studio
    material_identity.public(root)
    d, proj, image = make_job(root, name=JOB)
    # A second version of an image, with its independent source and edit note.
    from PIL import Image
    other = d/"one.png"
    Image.new("RGB", (32, 18), "yellow").save(other)
    lib = store.load_library(d)
    extra = store.snapshot(d, lib, 1, other, "alternative")
    lib["edit_notes"][extra["id"]] = "保存した編集メモ"
    store.commit_library(d, lib, "add")
    choose(d, image)
    context = store.read(d/"material_context.json")
    context.update(trello_url="https://trello.com/c/AbcDE012", project_id="trello-AbcDE012")
    store.save(d/"material_context.json", context)
    store.save(store.project_file(root, context["project_id"]), dict(proj, project_id=context["project_id"], jobs=[JOB]))
    guard = SimpleNamespace(lock=threading.RLock(), intake_open=lambda: True, _busy=lambda: False)
    module = SimpleNamespace(OUTPUT_ROOT=root, _deploy_guard=guard)
    v = vault.Vault(module, lambda: False)
    monkeypatch.setattr(vault, "current", v)
    monkeypatch.setattr(peer, "private_ip", lambda: "10.0.0.1")
    objects = {}
    def request(self, method, name, data=b""):
        if name == "space":
            return vault.encode(dict(reserve=2_700_000_000, free=4_000_000_000, available=1_000_000_000, used=0))
        if method == "PUT":
            assert name == peer.digest(data) and data.startswith(b"SMV1")
            assert b"PK\x03\x04" not in data and JOB.encode() not in data
            objects[name] = data
        return objects[name]
    monkeypatch.setattr(peer.Client, "request", request)
    gate, _ = v.connect()
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(material_archive, "PUBLIC", key.public_key())
    now = int(time.time())
    def sign(**opts):
        data = dict(purpose="material-public-v2", card="AbcDE012", channel="economy", job="", script="",
                    video="Abc1234DEfg", published=now - 30*86400, checked=now)
        raw = vault.encode(dict(data, **opts))
        return base64.b64encode(key.sign(raw) + raw).decode()
    return client, headers, v, gate, d, d/extra["filename"], objects, sign


def submit(setup, legacy=False):
    client, headers, v, gate, d, old, objects, sign = setup
    hand = store.handoff(d)
    if legacy:
        result = client.get(f"/materials/jobs/{JOB}/download")
    else:
        result = client.post(f"/api/material-jobs/{JOB}/export",
                             json={"revision": hand["material_revision"], "selection_hash": hand["selection_hash"]},
                             headers=headers)
    assert result.status_code == 200
    data = result.data
    result.close()
    folder, = list(v.pending.iterdir())
    return folder, data


@pytest.mark.parametrize("legacy", [True, False])
def test_real_zip_and_new_worker_retry(setup, tmp_path, legacy):
    client, headers, v, gate, d, old, objects, sign = setup
    folder, data = submit(setup, legacy)
    saved = gate.space
    gate.space = lambda: {"available": 0}
    with pytest.raises(peer.Hold, match="reserve"):
        v.transfer(gate, folder)
    assert old.exists() and (folder/"local_ok").exists() and not list(v.ready.iterdir())
    gate.space = saved
    v2 = vault.Vault(v.module, lambda: False)
    v2.send(gate, folder)
    ref, = list(v.ready.glob("*/*.json"))
    doc = vault.fetch(gate, vault.read(ref)["oid"])
    check = tmp_path/"isolate"
    check.mkdir()
    new, hand = vault.rebuild(doc, check, gate)
    assert hand["ready_for_editing"] and (check/f"materials_{JOB}.zip").read_bytes() == data
    assert store.load_library(new)["edit_notes"] == store.load_library(d)["edit_notes"]
    assert (new/old.relative_to(d)).read_bytes() == old.read_bytes()
    assert not list(v.pending.iterdir())
    with pytest.raises(peer.Hold, match="later_edit"):
        v.process(gate, sign())
    assert old.is_file()


def aged(setup):
    client, headers, v, gate, d, old, objects, sign = setup
    for path in list(d.rglob("*")) + list((v.root/"material_projects").glob("*")):
        if path.is_file():
            os.utime(path, (1_650_000_000, 1_650_000_000))
    folder, _ = submit(setup, True)
    v.send(gate, folder)
    return next(v.ready.glob("*/*.json"))


def test_no_early_or_changed_or_wrong_job(setup):
    *_, v, gate, d, old, objects, sign = setup
    ref = aged(setup)
    now = int(time.time())
    for proof in [sign(published=now-29*86400), sign(checked=now-21601, published=now-31*86400),
                  sign(script="bad"), sign(job="../bad"), sign(channel="other")]:
        with pytest.raises(peer.Hold):
            v.retire(gate, proof, ref)
    for proof in [sign(card="wrong123"), sign(channel="russia")]:
        v.process(gate, proof)
    assert old.exists()
    (d/"other.txt").write_bytes(b"modified")
    with pytest.raises(peer.Hold):
        v.retire(gate, sign(), ref)
    assert old.exists()


def test_corrupt_and_busy_then_after_30_days_and_reopen(setup):
    client, headers, v, gate, d, old, objects, sign = setup
    original = old.read_bytes()
    ref = aged(setup)
    doc = vault.fetch(gate, vault.read(ref)["oid"])
    target = doc["objects"][peer.digest(original)][0]
    saved = objects[target]
    objects[target] = b"broken"
    with pytest.raises(peer.Hold):
        v.process(gate, sign())
    assert old.exists()
    objects[target] = saved
    v.module._deploy_guard._busy = lambda: True
    with pytest.raises(peer.Hold, match="busy"):
        v.process(gate, sign())
    v.module._deploy_guard._busy = lambda: False
    v.process(gate, sign())
    assert not old.exists() and (d/"images"/"one.png").exists()
    daily = vault.read(next((v.state/"daily").glob("*.json")))
    stats = daily["decisions"]["retired-"+vault.tag(JOB)]
    assert stats["files"] == 1 and "free_before" in stats and "free_after" in stats
    assert store.handoff(d)["ready_for_editing"]
    objects[target] = b"broken"
    assert client.get(f"/materials/jobs/{JOB}").status_code == 503
    assert not old.exists()
    objects[target] = saved
    assert client.get(f"/materials/jobs/{JOB}").status_code == 200
    assert old.read_bytes() == original
    v.process(gate, sign())
    assert old.exists()


@pytest.mark.parametrize("target", ["local", "remote", "backfill"])
def test_verification_uses_only_the_vault_volume_and_preserves_sources(setup, monkeypatch, target):
    client, headers, v, gate, d, old, objects, sign = setup
    if target == "backfill":
        held_export(setup, monkeypatch, ".unknown")
    else:
        folder, _ = submit(setup)
    before = (old.read_bytes(), store.load_library(d))
    restored = []
    probe = vault.edit_probe

    def observe(copy):
        # Only the probe runs in a private, empty tree on the persistent volume.
        scratch = copy.parent.parent
        assert scratch.parent == v.state and scratch.name.startswith("verify-")
        assert copy != d and (scratch / ("materials_" + JOB + ".zip")).is_file()
        restored.append(scratch)
        probe(copy)

    monkeypatch.setattr(vault, "edit_probe", observe)
    if target == "backfill":
        v.backfill(gate)
    elif target == "local":
        with pytest.raises(peer.Hold):
            v.transfer(None, folder)
        assert (folder/"local_ok").exists()
    else:
        v.send(gate, folder)
        assert list(v.ready.glob("*/*.json"))
    assert len(restored) == 1 and not restored[0].exists()
    assert (old.read_bytes(), store.load_library(d)) == before


@pytest.mark.parametrize("reason", ["space", "busy", "probe", "space_after_copy"])
def test_verification_holds_before_publication_without_touching_existing_material(setup, monkeypatch, reason):
    client, headers, v, gate, d, old, objects, sign = setup
    folder, _ = submit(setup)
    other = v.state/"verify-unrelated"
    other.mkdir()
    (other/"keep").write_bytes(b"untouched")
    before = (old.read_bytes(), store.load_library(d))
    checker = vault.LocalSnapshot(folder)
    with monkeypatch.context() as change:
        if reason == "space":
            # Enough for small test files but not for the protected capacity as well.
            change.setattr(vault.shutil, "disk_usage", lambda _: SimpleNamespace(
                free=vault.RECOVERY_RESERVE + vault.LOCAL_BUFFER + 1))
            change.setattr(checker, "get", lambda part: pytest.fail("must check free space before restore"))
        if reason == "probe":
            def broken_probe(copy):
                raise OSError("simulated edit failure")
            change.setattr(vault, "edit_probe", broken_probe)
        if reason == "space_after_copy":
            actual_get = checker.get
            def fill(part):
                change.setattr(vault.shutil,"disk_usage",lambda _: SimpleNamespace(free=1))
                return actual_get(part)
            change.setattr(checker,"get",fill)
        if reason == "busy":
            change.setattr(vault,"VERIFY_LOCK",threading.Lock())
            vault.VERIFY_LOCK.acquire()
        with pytest.raises((peer.Hold, OSError)):
            checker.verify(scratch=v.state)
    assert not (folder/"local_ok").exists() and (folder/"receipt.gz").is_file()
    assert not list(v.ready.glob("*/*.json")) and list(v.state.glob("verify-*")) == [other]
    assert (other/"keep").read_bytes() == b"untouched"
    assert (old.read_bytes(),store.load_library(d)) == before
    checker.verify(scratch=v.state)
    assert (folder/"local_ok").exists() and list(v.state.glob("verify-*")) == [other]


def test_pre_retire_verification_also_stays_on_volume(setup, monkeypatch):
    client, headers, v, gate, d, old, objects, sign = setup
    ref = aged(setup)
    probe = vault.edit_probe
    checks = []

    def observe(copy):
        assert copy.parent.parent.parent == v.state
        checks.append(copy)
        probe(copy)

    monkeypatch.setattr(vault, "edit_probe", observe)
    with monkeypatch.context() as limited:
        limited.setattr(vault.shutil, "disk_usage", lambda _: SimpleNamespace(free=vault.RECOVERY_RESERVE))
        with pytest.raises(peer.Hold, match="restore_space"):
            v.retire(gate, sign(), ref)
        assert old.is_file() and not checks
    v.retire(gate, sign(), ref)
    assert len(checks) == 1 and not checks[0].exists()


def test_leftovers_and_space_warn_without_touching_earlier_copies(setup, monkeypatch, capsys):
    client, headers, v, gate, d, old, objects, sign = setup
    folder, _ = submit(setup)
    checker = vault.LocalSnapshot(folder)
    with monkeypatch.context() as just_enough:
        just_enough.setattr(vault.shutil,"disk_usage",lambda _: SimpleNamespace(
            free=vault.LOCAL_BUFFER + vault.RECOVERY_RESERVE + 250_000_000))
        checker.verify()  # Even if omitted, a running service uses its vault volume.
    assert "verify_warning left=0" in capsys.readouterr().out
    for i in range(2):
        other = v.state/f"verify-interrupted-{i}"
        other.mkdir()
        (other/"keep").write_bytes(b"unchanged")
    ready = (folder/"local_ok").read_bytes()
    with pytest.raises(peer.Hold, match="verify_leftovers"):
        checker.verify(scratch=v.state)
    assert "verify_warning left=2" in capsys.readouterr().out
    assert (folder/"local_ok").read_bytes() == ready
    assert [(p/"keep").read_bytes() for p in v.state.glob("verify-*")] == [b"unchanged"]*2


def test_restore_estimate_charges_every_duplicate_and_zip_entry():
    doc = {"files": {"job/a":["s",900_000_000,0],"job/b":["s",900_000_000,0]},
           "zip":[{"sha":"s"},{"raw":"YWJj"}]}
    assert vault.restore_bytes(doc) >= 2_700_000_003


def test_reconstructed_is_explicit(setup):
    client, headers, v, gate, d, old, objects, sign = setup
    hand = store.handoff(d)
    store.save(d/"material_last_export.json", dict(revision=hand["material_revision"],
               selection_hash=hand["selection_hash"], exported_at=hand["exported_at"]))
    v.backfill(gate)
    ref, = list(v.ready.glob("*/*.json"))
    assert vault.read(ref)["origin"] == "reconstructed"


def held_export(setup, monkeypatch, name=".jabcdefgh"):
    client, headers, v, gate, d, *_ = setup
    path = d/name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"partial bytes must survive")
    hand = store.handoff(d)
    result = client.post(f"/api/material-jobs/{JOB}/export",
                         json={"revision": hand["material_revision"], "selection_hash": hand["selection_hash"]},
                         headers=headers)
    assert result.status_code == 200 and result.data.startswith(b"PK")
    result.close()
    assert JOB in v.retry and not list(v.pending.iterdir())
    # Accommodate filesystems with coarse timestamp granularity.
    last = d/"material_last_export.json"
    later = time.time_ns() + 2_000_000_000
    os.utime(last, ns=(later, later))
    v.backfill(gate)
    assert not list(v.pending.iterdir())  # still fresh
    monkeypatch.setattr(vault.time, "time_ns", lambda: later + vault.QUIET_NS + 1)
    return path


def test_recover_old_scratch_when_idle_and_queue_until_space_returns(setup, monkeypatch, capsys):
    client, headers, v, gate, d, old, objects, sign = setup
    path = held_export(setup, monkeypatch)
    with pytest.raises(peer.Hold, match="changing"):
        list(vault.files(d))
    before = {p: store.digest(p) for p in d.rglob("*") if p.is_file()}
    v.backfill(gate, only={JOB})
    folder, = v.pending.iterdir()
    doc = json.loads(gzip.decompress((folder/"receipt.gz").read_bytes()))
    assert doc["origin"] == "reconstructed" and not doc["local_only"] and not doc.get("sources")
    assert vault.read(folder/"local_ok")["zip_sha"] == doc["zip_sha"]
    assert not list(v.ready.iterdir()) and not list(v.state.glob("recover-*"))
    for source, sha in before.items():
        assert store.digest(source) == sha == store.digest(folder/sha)
        assert not (folder/sha).samefile(source)
    assert "job/" + path.name in doc["files"]
    assert path.name not in capsys.readouterr().out
    v.backfill(gate)
    assert list(v.pending.iterdir()) == [folder]
    saved = gate.space
    gate.space = lambda: {"available": 0}
    with pytest.raises(peer.Hold, match="reserve"):
        v.transfer(gate, folder)
    gate.space = saved
    v.transfer(gate, folder)
    ref, = v.ready.glob("*/*.json")
    restored = vault.fetch(gate, vault.read(ref)["oid"])
    assert restored["files"] == doc["files"] and restored["zip_sha"] == doc["zip_sha"]
    assert path.exists() and old.exists()
    with pytest.raises(peer.Hold, match="changing"):
        list(vault.files(d))


@pytest.mark.parametrize("name", ["unrecognized.tmp", ".unknown/data.bin", ".unknown/.jabcdefgh", ".unknown"])
def test_unrecognized_names_stay_on_original_disk_even_if_peer_has_space(setup, monkeypatch, name):
    client, headers, v, gate, d, old, objects, sign = setup
    path = held_export(setup, monkeypatch, name)
    before = dict(objects)
    v.backfill(gate)
    folder, = v.pending.iterdir()
    with pytest.raises(peer.Hold, match="local_only"):
        v.transfer(gate, folder)
    assert before == objects and not list(v.ready.iterdir())
    assert (folder/"local_ok").exists() and (folder/store.digest(path)).read_bytes() == path.read_bytes()
    path.write_bytes(b"later version")
    vault.LocalSnapshot(folder).verify()
    assert path.read_bytes() == b"later version"


def test_verified_recovery_survives_failed_refresh_until_a_new_one_is_verified(setup, monkeypatch):
    client, headers, v, gate, d, old, objects, sign = setup
    held_export(setup, monkeypatch, ".unknown")
    v.backfill(gate)
    first, = v.pending.iterdir()
    last = d/"material_last_export.json"
    saved = vault.read(last)
    newer = vault.datetime.fromisoformat(saved["exported_at"]) + vault.timedelta(seconds=3)
    store.save(last, dict(saved, exported_at=newer.isoformat()))
    os.utime(last, ns=(time.time_ns(), time.time_ns()))
    with monkeypatch.context() as limited:
        limited.setattr(vault.shutil, "disk_usage", lambda _: SimpleNamespace(free=12))
        v.backfill(gate)
    assert list(v.pending.iterdir()) == [first] and (first/"local_ok").exists()
    v.backfill(gate)
    second, = v.pending.iterdir()
    assert first != second and (second/"local_ok").exists()
    assert json.loads(gzip.decompress((second/"receipt.gz").read_bytes()))["when"] == newer.isoformat()


def test_new_file_after_last_export_is_not_an_abandoned_write(setup, monkeypatch):
    client, headers, v, gate, d, *_ = setup
    path = held_export(setup, monkeypatch)
    after = (d/"material_last_export.json").stat().st_mtime_ns + 1_000_000_000
    os.utime(path, ns=(after, after))
    monkeypatch.setattr(vault.time, "time_ns", lambda: after + vault.QUIET_NS + 1)
    with pytest.raises(peer.Hold, match="later_edit"):
        vault.held_files(d)
    v.backfill(gate)
    assert path.exists() and not list(v.pending.iterdir())


@pytest.mark.parametrize("failure", ["revision", "selection", "busy", "space", "scratch", "added", "corrupt"])
def test_do_not_publish_incomplete_recovery(setup, monkeypatch, failure):
    client, headers, v, gate, d, old, objects, sign = setup
    path = held_export(setup, monkeypatch)
    if failure in ("revision", "selection"):
        last = vault.read(d/"material_last_export.json")
        last["revision" if failure == "revision" else "selection_hash"] = "different"
        store.save(d/"material_last_export.json", last)
    elif failure == "busy":
        v.module._deploy_guard._busy = lambda: True
    elif failure == "space":
        monkeypatch.setattr(vault.shutil, "disk_usage", lambda _: SimpleNamespace(free=vault.RECOVERY_RESERVE))
    else:
        verify = vault.LocalSnapshot.verify
        def interrupt(self, **kwargs):
            if failure == "corrupt":
                (self.folder/store.digest(old)).write_bytes(b"broken")
            verify(self, **kwargs)
            if failure == "scratch":
                path.write_bytes(b"still writing")
            elif failure == "added":
                (d/"new.txt").write_bytes(b"changed")
        monkeypatch.setattr(vault.LocalSnapshot, "verify", interrupt)
    v.backfill(gate)
    assert not list(v.pending.iterdir()) and not list(v.ready.iterdir())
    assert not list(v.state.glob("recover-*")) and path.exists() and old.exists()


def test_refuse_public_route(monkeypatch):
    monkeypatch.setattr(peer.socket, "getaddrinfo", lambda *args: [(0, 0, 0, "", ("203.0.113.3", 16483))])
    with pytest.raises(peer.Hold, match="network"):
        peer.private_ip()


def test_daily_scan_once_when_idle_and_preserve_previous_measurements(setup, monkeypatch):
    import material_space
    client, headers, v, gate, d, old, objects, sign = setup
    now = vault.datetime.now(vault.JST).replace(hour=5)
    previous = now - vault.timedelta(days=1)
    v.module._space_snapshot = {"checked": int(previous.timestamp()), "free_after": 10}
    scans = []
    def scan(module, read_only):
        scans.append(1)
        return {"checked": int(now.timestamp()), "free_after": 20}
    monkeypatch.setattr(material_space, "scan", scan)
    v.module._deploy_guard._busy = lambda: True
    v.daily(None, now)
    assert not scans
    v.module._deploy_guard._busy = lambda: False
    v.daily(gate.space(), now)
    v.daily(gate.space(), now)
    assert len(scans) == 1
    v.audit(key="test", result="later_edit")
    day = vault.read(next((v.state/"daily").glob("*.json")))
    assert day["decisions"]["test"]["result"] == "later_edit"
    assert day["peer"] == gate.space() and len(day["scans"]) == 2


def test_history_after_publish_with_pending_staff_export(setup, monkeypatch):
    import production_history as history
    client, headers, v, gate, d, old, objects, sign = setup
    monkeypatch.setattr(history, "PUBLIC", material_archive.PUBLIC)
    (d/"manuscript.txt").write_text("台本原稿", encoding="utf-8")
    folder, exported = submit(setup, False)
    old_copy = folder/old.stem
    assert old_copy.exists()
    for path in d.rglob("*"):
        if path.is_file():
            os.utime(path, (1_650_000_000, 1_650_000_000))
    receipt = (folder/"receipt.gz").read_bytes()
    packet = sign(purpose=history.PURPOSE, diagram="")
    saved = gate.space
    gate.space = lambda: {"available": 0}
    with pytest.raises(peer.Hold, match="history_reserve"):
        v.process(gate, packet)
    assert old_copy.exists() and old.exists() and not history.retired(d)
    gate.space = saved
    assert v.process(gate, packet) == "retired"
    assert not old.exists() and not old_copy.exists() and not list((d/"material_assets").glob("*.png"))
    assert exported.startswith(b"PK") and receipt == (folder/"receipt.gz").read_bytes()
    record = history.read(history.marker(d))
    history.verify_snapshot(gate.get(record["mirror"]), record["text"])
    assert "保存した編集メモ" in client.get("/production-history/" + d.name).text


def test_daily_history_counts_exclude_legacy_and_retries(setup, capsys):
    v = setup[2]
    capsys.readouterr()
    v.audit(key="public-test1", result="unmatched")
    v.audit(key="public-test2", result="no_match")
    v.audit(key="public-test3", result="busy", policy="studio-history-v1")
    v.audit(key="public-test3", result="retired", policy="studio-history-v1")
    v.audit(key="public-test3", result="retired", policy="studio-history-v1")
    output = capsys.readouterr().out
    assert "checked=2 unmatched=1 retired=0 already=0 no_media=0 held=1" in output
    assert output.count("checked=2 unmatched=1 retired=1 already=0 no_media=0 held=0") == 1
    assert "public-test" not in output
