"""Offline integration checks for persistent adoption and channel isolation."""
import errno
import csv
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as appmod
import material_routes
import material_store as store
from pipeline import SentencePipeline


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "output")
    appmod.OUTPUT_DIR.mkdir()
    monkeypatch.setattr(appmod, "APP_PASSWORD", "test-password")
    appmod.app.config.update(TESTING=True)
    material_routes.ACTIVE.clear()
    client = appmod.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["material_csrf"] = "offline-token"
    return client, {"X-Material-CSRF": "offline-token"}, tmp_path


def make_job(root, name="sample", channel="economy"):
    d = root / "output" / name
    (d / "images").mkdir(parents=True)
    project = store.create_project(root, channel, "試験用の原稿", {
        "worldview_desc": "same flat drawing", "style_lock": True,
        "provider": "gpt-image", "openai_quality": "medium", "style_preset": "flat_infographic"
    })
    store.bind_job(root, d, project)
    store.save(d / "job.json", {"status": "completed", "channel_id": project["source_channel_id"]})
    store.save(d / "rows_progress.json", {"rows": [
        {"no": 1, "chapter_index": 1, "sentence": "価格と供給の関係を見ます。", "route": "diagram", "filename": "one.png", "display": "image"},
        {"no": 2, "chapter_index": 1, "sentence": "前の図を見ながら続けます。", "display": "hold"},
        {"no": 3, "chapter_index": 2, "sentence": "次の話です。", "display": "none"},
    ]})
    Image.new("RGB", (32, 18), "blue").save(d / "images" / "one.png")
    lib = store.load_library(d)
    store.sync_originals(d, lib)
    store.commit_library(d, lib, "sync")
    return d, project, lib["candidates"]["1"][0]


def choose(d, candidate):
    return store.selection_change(d, {"revision": store.load_library(d)["revision"], "no": 1,
                                      "action": "select", "candidate_id": candidate["id"]})




def test_archive_proof_and_safe_compaction(studio, monkeypatch):
    import base64
    import hashlib
    import os
    import shutil
    import time
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import material_archive as archive

    client, _, root = studio
    now = int(time.time())
    job = "20260801_121314_abcdef"
    d, _, image = make_job(root, name=job)
    context = store.read(d / "material_context.json")
    context.update(trello_url="https://trello.com/c/AbcDE012", project_id="trello-AbcDE012")
    store.save(d / "material_context.json", context)
    choose(d, image)
    lib = store.load_library(d)
    lib["requests"]["old"] = {"status": "completed", "no": 1, "finished_at": "2026-08-01T00:00:00+00:00"}
    store.commit_library(d, lib, "fixture")
    exported = store.handoff(d)
    blob = d / image["filename"]
    scratch = d / "material_operations" / "old" / "1.png"
    scratch.parent.mkdir(parents=True)
    shutil.copyfile(blob, scratch)
    unverified = scratch.with_name("2.png")
    unverified.write_bytes(b"not archived")
    published = now - 30 * 86400
    for f in d.rglob("*"):
        if f.is_file():
            os.utime(f, (published - 60, published - 60))
    p = dict(purpose="material-dedup-v1", job=job, card="AbcDE012", channel="economy",
             video="Abc1234DEfg", archive="e"*64, assets=hashlib.sha256(image["sha256"].encode()).hexdigest(),
             selection=exported["selection_hash"], revision=exported["material_revision"],
             published=published, checked=now)
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(archive, "PUBLIC", key.public_key())

    def packet(**delta):
        raw = json.dumps(dict(p, **delta), sort_keys=True, separators=(",", ":")).encode()
        return base64.b64encode(key.sign(raw) + raw).decode()

    with pytest.raises(InvalidSignature):
        archive.verify(base64.b64encode(b"x" * 200).decode(), now)
    for bad in ({"job": "../images"}, {"published": published + 1}, {"checked": now + 30}):
        with pytest.raises(ValueError):
            archive.verify(packet(**bad), now)
    with pytest.raises(ValueError):
        archive.verify(packet(), now + 21600)
    assert archive.verify(packet(), now) == p
    for bad in ({"card": "WrongID1"}, {"revision": 93}, {"selection": "0"*64}, {"assets": "1"*64}):
        assert archive.compact(root / "output", dict(p, **bad), now) == 0
    import material_comments
    with monkeypatch.context() as ctx:
        ctx.setattr(material_comments, "counts", lambda _: {"open": 1})
        assert archive.compact(root / "output", p, now) == 0
    assert not scratch.samefile(blob)
    archive.compact(root / "output", p, now)
    assert scratch.samefile(blob)
    assert store.digest(scratch) == image["sha256"] and unverified.read_bytes() == b"not archived"
    original = d / "images" / "one.png"
    assert not original.samefile(blob)
    original.write_bytes(b"later edit")
    assert archive.compact(root / "output", p, now) == 0
    assert store.digest(blob) == image["sha256"] and original.read_bytes() == b"later edit"


def test_standalone_job_requires_full_signed_manuscript():
    import hashlib
    import material_archive
    body = "別の案件の文章を混ぜない" * 70
    d = {"context": {"project_id": "ms-" + "0" * 32, "trello_url": ""},
         "rows": [{"sentence": body + "　\n"}]}
    p = {"card": "AbcDE012", "script": hashlib.sha256(body.encode()).hexdigest()}
    assert material_archive.same_project(d, p)
    assert not material_archive.same_project(d, dict(p, script=""))
    d["rows"].append({"sentence": "後から追記"})
    assert not material_archive.same_project(d, p)
    d["rows"].pop()
    d["context"]["trello_url"] = "https://trello.com/c/Other012"
    assert not material_archive.same_project(d, p)


def test_heartbeat_proof_cannot_affect_liveness(monkeypatch):
    import time
    import material_archive
    import subsk_gateway
    seen = []
    def bad(value):
        seen.append(value)
        raise RuntimeError()
    monkeypatch.setattr(material_archive, "offer", bad)
    for age in (0, 400):
        body = json.dumps({"ts": time.time() - age, "material_archive": "opaque"}).encode()
        monkeypatch.setattr(subsk_gateway, "_storage", lambda *a, **kw: (200, body))
        assert subsk_gateway._worker_alive() is (age == 0)
    assert seen == ["opaque"]


def test_only_list_uses_small_private_previews(studio, monkeypatch):
    client, _, root = studio
    d, _, tiny = make_job(root)
    path = d / "images" / "large.png"
    # A valid PNG with a large ancillary field, independent of generator/API availability.
    from PIL.PngImagePlugin import PngInfo
    metadata = PngInfo()
    metadata.add_text("fixture", "x" * 40_000)
    Image.new("RGBA", (1280, 720), (20, 40, 50, 120)).save(path, pnginfo=metadata)
    lib = store.load_library(d)
    c = store.snapshot(d, lib, 1, path, "試験用")
    store.commit_library(d, lib, "sync")
    url = "/materials/asset/sample/" + c["id"]
    files = {p: p.stat().st_size for p in d.rglob("*") if p.is_file()}
    small = client.get(url + "?view=card")
    assert small.status_code == 200 and small.mimetype == "image/webp"
    assert small.cache_control.private and not small.cache_control.public
    assert len(small.data) < path.stat().st_size
    with Image.open(io.BytesIO(small.data)) as image:
        assert image.size == (640, 360) and image.mode == "RGBA"
    conditional = {"If-None-Match": small.headers["ETag"]}
    # A list can contain hundreds of images. Revalidation after eviction or a
    # worker restart must not need an image slot, even with a weak validator.
    material_routes._card_image.cache_clear()
    with monkeypatch.context() as patch:
        patch.setattr(material_routes, "_card_image", lambda *args: pytest.fail("re-encoded unchanged card"))
        for prefix in ("", "W/"):
            cached = client.get(url + "?view=card", headers={"If-None-Match": prefix + small.headers["ETag"]})
            assert cached.status_code == 304 and not cached.data
            assert cached.headers["ETag"] == small.headers["ETag"] and cached.cache_control.private
    assert client.get(url + "?view=card", headers={"If-None-Match": '"old"'}).data == small.data
    assert client.get(url, headers=conditional).data == path.read_bytes()
    assert client.get("/materials/asset/sample/" + tiny["id"] + "?view=card").data == (d / tiny["filename"]).read_bytes()
    assert files == {p: p.stat().st_size for p in d.rglob("*") if p.is_file()}
    # Access checks must happen before serving a cached preview.
    with client.session_transaction() as session:
        session.clear()
    assert client.get(url + "?view=card").status_code != 200
    assert client.get(url + "?view=card", headers=conditional).status_code not in (200, 304)


def test_card_lookup_tracks_atomic_library_replacement(studio, monkeypatch):
    client, _, root = studio
    d, _, item = make_job(root)
    url = "/materials/asset/sample/" + item["id"] + "?view=card"
    original = store.load_library
    loads = []
    def counted(path):
        loads.append(path)
        return original(path)
    monkeypatch.setattr(store, "load_library", counted)
    for _ in range(3):
        with client.get(url) as response:
            assert response.status_code == 200 and response.cache_control.private
    assert loads == [d]
    lib = original(d)
    lib["candidates"].clear()
    store.commit_library(d, lib, "test")
    assert client.get(url, headers={"If-None-Match": '"card-v1-' + item["sha256"] + '"'}).status_code == 409
    assert loads == [d, d]


def test_card_pressure_leaves_room_for_original_and_probe(studio, monkeypatch):
    import threading
    from PIL.PngImagePlugin import PngInfo
    client, _, root = studio
    d, _, _ = make_job(root)
    path = d / "images" / "full.png"
    metadata = PngInfo()
    metadata.add_text("fixture", "x" * 40_000)
    Image.new("RGB", (720, 480), "red").save(path, pnginfo=metadata)
    lib = store.load_library(d)
    item = store.snapshot(d, lib, 1, path, "original")
    store.commit_library(d, lib, "sync")
    url = "/materials/asset/sample/" + item["id"]
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(material_routes, "_CARD_SLOTS", slots)
    with slots:
        busy = client.get(url + "?view=card")
        assert busy.status_code == 429 and busy.headers["Retry-After"] == "1" and busy.cache_control.no_store
        assert client.get(url).data == path.read_bytes()
        assert client.get("/version", headers={"User-Agent": "Render/1.0"}).get_json()["ready"]
    assert client.get(url + "?view=card").mimetype == "image/webp"


def test_suasi_pose_selector_is_scoped_and_saved_with_new_candidate(studio, monkeypatch):
    import generator
    import suasi_presenter
    client, headers, root = studio
    d, _, old = make_job(root, channel="otona")
    context = store.read(d/'material_context.json')
    context['profile']['worldview_desc'] = '[OTONA_SUASI_B_V1]'
    store.save(d/'material_context.json', context)
    assert 'id="suasi-pose"' in client.get('/materials/jobs/sample').text
    monkeypatch.setattr(appmod, 'resolve_channel_keys', lambda c: {'openai':'test-only','gemini':'','anthropic':''})
    seen=[]
    def generate(**kwargs):
        entry = kwargs['prompts'][0]
        seen.append(entry)
        target = kwargs['output_dir']/'1.png'
        Image.new('RGB',(800,450),'white').save(target)
        recipe = suasi_presenter.compose_presenter(target,suasi_presenter.load_artwork(entry['suasi_pose']),entry['suasi_pose'])
        return [{'success':True,'filename':'1.png','presenter':recipe}]
    monkeypatch.setattr(generator,'run_parallel_generation',generate)
    revision = store.load_library(d)['revision']
    body={'request_id':'pose-choice','revision':revision,'no':'1','kind':'generate','count':'1','suasi_pose':'explaining'}
    response=client.post('/api/material-jobs/sample/variant',data=body,headers=headers)
    assert response.status_code == 200, response.text
    candidates=response.get_json()['library']['candidates']['1']
    assert candidates[0]['id'] == old['id'] and len(candidates)==2
    assert candidates[1]['presenter']['pose_id']=='explaining'
    assert seen[0]['suasi_pose_override'] is True
    assert response.get_json()['library']['selections']=={}
    body.update(request_id='bad-pose',revision=response.get_json()['library']['revision'],suasi_pose='unknown')
    assert client.post('/api/material-jobs/sample/variant',data=body,headers=headers).status_code==409
    assert len(seen)==1
    context['profile']['worldview_desc']='[OTONA_TV_V1]'
    store.save(d/'material_context.json',context)
    assert 'id="suasi-pose"' not in client.get('/materials/jobs/sample').text
    body.update(request_id='wrong-style',suasi_pose='pointing')
    assert client.post('/api/material-jobs/sample/variant',data=body,headers=headers).status_code==409
    assert len(seen)==1


def test_channel_entry_templates_and_no_secret_output(studio, monkeypatch):
    client, _, root = studio
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "do-not-print-this")
    for channel in ("economy", "russia", "china", "success"):
        response = client.get("/materials?channel=" + channel)
        assert response.status_code == 200
        assert "素材スタジオ" in response.text
        assert "do-not-print-this" not in response.text
    assert "https://zukai.apprendre.jp/" in client.get("/materials?channel=russia").text
    assert client.get("/?channel_id=nonexistent").status_code == 400
    make_job(root)
    assert "/progress/sample" in client.get("/?channel_id=keizai").text
    assert "/progress/sample" not in client.get("/?channel_id=roshia").text


def test_auth_csrf_and_login_return(studio):
    client, headers, _ = studio
    assert client.post("/api/material-projects", json={}).status_code == 403
    client.get("/logout")
    assert client.get("/api/material-projects/x").status_code == 401
    assert client.get("/api/material-generation-board").status_code == 401
    assert client.post("/api/material-projects", json={}, headers=headers).status_code == 401
    response = client.get("/materials?channel=economy")
    assert response.status_code == 302
    response = client.post("/login", data={"password": "test-password"})
    assert response.headers["Location"] == "/materials?channel=economy"


def test_live_board_is_global_fifo_read_only_and_excludes_private_settings(studio, monkeypatch):
    client, _, root = studio
    monkeypatch.setattr(appmod, "_RUNNING", {"job_id": "other-channel"})
    monkeypatch.setattr(appmod, "_QUEUE", ["queued-first", "queued-second"])
    states = {
        "other-channel": {"channel_id": "roshia", "title": "他のチャンネル", "status": "running", "percent": 34},
        "queued-first": {"channel_id": "keizai", "title_override": "入力した題", "status": "queued"},
        "queued-second": {"channel_id": "seikou", "title": "次の案件", "status": "queued"},
    }
    for state in states.values():
        state.update(openai_api_key="not-for-the-browser", manuscript_text="private-full-script")
    monkeypatch.setattr(appmod, "_get_job_state", lambda jid: states[jid])
    before = sorted(str(p) for p in root.rglob("*"))
    response = client.get("/api/material-generation-board")
    board = response.get_json()
    assert response.headers["Cache-Control"] == "no-store"
    assert board["running"]["id"] == "other-channel"
    assert [j["id"] for j in board["waiting"]] == ["queued-first", "queued-second"]
    assert board["waiting"][0]["title"] == "入力した題"
    for path in ("/materials", "/materials?channel=economy"):
        assert "他のチャンネル" in client.get(path).text
        assert "順番待ち" in client.get(path).text
    assert "not-for-the-browser" not in response.text and "private-full-script" not in response.text
    assert sorted(str(p) for p in root.rglob("*")) == before
    monkeypatch.setattr(appmod, "_RUNNING", {"job_id": None})
    monkeypatch.setattr(appmod, "_QUEUE", [])
    assert client.get("/api/material-generation-board").get_json() == {
        "running": None, "waiting": [], "stopped": [], "accepting": True, "other_operations": 0,
        "storage": board["storage"]}


def test_scene_fix_entry_preserves_chosen_channel(studio):
    client, _, _ = studio
    page = client.get("/scene-fix?channel_id=keizai")
    assert '<option value="keizai" selected>' in page.text
    assert client.get("/scene-fix?channel_id=unknown").status_code == 400


def test_manual_revision_flag_survives_adoption_and_export_records_content(studio):
    client, headers, root = studio
    d, _, candidate = make_job(root)
    lib = store.selection_change(d, {"revision":store.load_library(d)["revision"], "no":1, "action":"flag", "note":"文字を確認"})
    lib = store.selection_change(d, {"revision":lib["revision"], "no":1, "action":"select", "candidate_id":candidate["id"]})
    assert lib["flags"]["1"] == "文字を確認"
    plan = client.get("/api/material-jobs/sample/handoff").get_json()
    assert not plan["ready_for_editing"] and plan["missing"][0]["reason"] == "文字を確認"
    expected = {"revision":plan["material_revision"], "selection_hash":plan["selection_hash"]}
    assert client.post("/api/material-jobs/sample/export", json=expected).status_code == 403
    response = client.post("/api/material-jobs/sample/export", json=expected, headers=headers)
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        exported = json.loads(archive.read("material-handoff.json"))
        assert exported["selection_hash"] == plan["selection_hash"]
        assert not exported["ready_for_editing"]
    receipt = client.get("/api/material-jobs/sample").get_json()["export"]
    assert receipt["last"] and not receipt["changed"]
    store.selection_change(d, {"revision":lib["revision"], "no":1, "action":"unflag"})
    assert client.get("/api/material-jobs/sample").get_json()["export"]["changed"]
    assert client.post("/api/material-jobs/sample/export", json=expected, headers=headers).status_code == 409
    assert store.read(d / "material_last_export.json")["selection_hash"] == plan["selection_hash"]


def test_same_job_cannot_resume_twice_across_old_and_new_entries(studio, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    _, _, root = studio
    legacy_job(root, "resume-race", "interrupted")
    monkeypatch.setattr(appmod, "_jobs", {})
    monkeypatch.setattr(appmod, "_QUEUE", [])
    monkeypatch.setattr(appmod, "_RUNNING", {"job_id": None})
    monkeypatch.setattr(appmod, "_build_resume_args", lambda jid: ((jid,), None))
    launched = []
    monkeypatch.setattr(appmod, "threading", SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=lambda: launched.append(kw["args"]))))
    def post(path):
        client = appmod.app.test_client()
        with client.session_transaction() as session:
            session.update(authenticated=True, material_csrf="token")
        return client.post(path, headers={"X-Material-CSRF":"token"}).status_code
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(post, ["/api/resume/resume-race", "/api/material-jobs/resume-race/resume"]))
    assert sorted(results) == [200,409] and launched == [("resume-race",)]


def test_generation_board_reports_guard_intake_without_private_details(studio, monkeypatch):
    from types import SimpleNamespace
    client, _, _ = studio
    monkeypatch.setattr(appmod, "_deploy_guard", SimpleNamespace(intake_open=lambda: False), raising=False)
    board = client.get("/api/material-generation-board").get_json()
    assert board["accepting"] is False
    assert set(board) == {"running", "waiting", "stopped", "accepting", "other_operations", "storage"}
    assert set(board["storage"]) == {"level", "message"}


def test_individual_work_counter_includes_legacy_route_and_releases_on_failure(studio, monkeypatch):
    client, _, _ = studio
    def individual_job(job_id, no):
        with appmod.app.test_client() as other:
            with other.session_transaction() as session:
                session["authenticated"] = True
            assert other.get("/api/material-generation-board").get_json()["other_operations"] == 1
        return appmod.jsonify(error="synthetic failure"), 500
    monkeypatch.setitem(appmod.app.view_functions, "api_regenerate", individual_job)
    assert client.post("/api/regenerate/synthetic/1").status_code == 500
    assert client.get("/api/material-generation-board").get_json()["other_operations"] == 0


def test_trello_identity_and_profile_freeze(studio):
    client, headers, root = studio
    body = {"channel_id": "economy", "title": "原稿A", "trello_url": "https://trello.com/c/Abcd1234/title"}
    one = client.post("/api/material-projects", json=body, headers=headers).get_json()["project"]
    two = client.post("/api/material-projects", json={**body, "title": "原稿B"}, headers=headers).get_json()["project"]
    assert one == two and one["project_id"] == "trello-Abcd1234"
    assert one["profile"]["coverage_mode"] == "scene"
    assert client.post("/api/material-projects", json={**body, "channel_id": "russia"}, headers=headers).status_code == 409
    config = {"style_lock": True}
    project = store.create_project(root, "success", "設定を保存", config)
    config["style_lock"] = False
    assert store.get_project(root, project["project_id"])["profile"]["style_lock"] is True
    assert client.get("/?project_id=" + one["project_id"]).status_code == 200
    direct = client.get("/materials?channel=economy&trello=https://trello.com/c/Abcd1234")
    assert direct.status_code == 302
    assert one["project_id"] in direct.headers["Location"]


@pytest.mark.parametrize("url", ["http://trello.com/c/Abcd1234", "https://trello.com.evil/c/Abcd1234", "https://trello.com/c/no"])
def test_bad_card_links(studio, url):
    client, headers, _ = studio
    assert client.post("/api/material-projects", json={"channel_id": "economy", "title": "x", "trello_url": url}, headers=headers).status_code == 409


def test_china_does_not_silently_spend_shared_keys(monkeypatch):
    for suffix in ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(suffix, "shared")
        monkeypatch.delenv("CHINA_" + suffix, raising=False)
    assert not any(appmod.resolve_channel_keys(appmod.get_channel("china")).values())
    monkeypatch.setenv("CHINA_OPENAI_API_KEY", "dedicated")
    assert appmod.resolve_channel_keys(appmod.get_channel("china"))["openai"] == "dedicated"


def test_adopted_file_survives_legacy_regeneration(studio):
    client, headers, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    Image.new("RGB", (32, 18), "red").save(d / "images" / "one.png")
    response = client.post("/api/material-jobs/sample/sync", headers=headers)
    assert response.status_code == 200
    lib = response.get_json()["library"]
    assert len(lib["candidates"]["1"]) == 2
    assert lib["selections"]["1"] == original["id"]
    assert store.digest(d / original["filename"]) == original["sha256"]
    assert client.get("/materials/jobs/sample").status_code == 200


def test_revision_and_cross_scene_validation(studio):
    client, headers, root = studio
    d, _, original = make_job(root)
    body = {"revision": 1, "no": 1, "action": "select", "candidate_id": original["id"]}
    assert client.post("/api/material-jobs/sample/selection", json=body, headers=headers).status_code == 200
    assert client.post("/api/material-jobs/sample/selection", json=body, headers=headers).status_code == 409
    assert client.post("/api/material-jobs/sample/selection", json={**body, "revision": 2, "no": 2}, headers=headers).status_code == 409
    before = store.load_library(d)
    with pytest.raises(ValueError):
        store.selection_change(d, {"revision": 2, "no": 1, "action": "select", "candidate_id": "wrong"})
    assert store.load_library(d) == before


def test_undo_and_flags_change_readiness(studio):
    _, _, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    assert store.handoff(d)["ready_for_editing"]
    store.selection_change(d, {"revision": 2, "no": 1, "action": "flag", "note": "ラベルを確認"})
    assert not store.handoff(d)["ready_for_editing"]
    store.selection_change(d, {"revision": 3, "no": 1, "action": "undo"})
    assert store.handoff(d)["ready_for_editing"]


def test_hold_cannot_cross_chapter_or_blank(studio):
    _, _, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    h = store.handoff(d)
    assert h["rows"][1]["hold_asset_id"] == original["id"]
    store.selection_change(d, {"revision": 2, "no": 3, "action": "hold"})
    assert not store.handoff(d)["ready_for_editing"]
    assert store.handoff(d)["rows"][2]["hold_asset_id"] is None


@pytest.mark.parametrize("path", ["../outside.png", "/absolute.png", "C:/file.png", "images\\one.png"])
def test_asset_path_validation(tmp_path, path):
    with pytest.raises(ValueError):
        store.safe_path(tmp_path, path)


def test_export_exact_adoption_and_no_video_approval(studio):
    client, _, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    response = client.get("/materials/jobs/sample/download")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        payload = json.loads(archive.read("material-handoff.json"))
        assert payload["ready_for_editing"] is True
        assert payload["approval"]["video_approved"] is False
        assert payload["cost"]["amount"] is None
        assert payload["rows"][1]["timing_status"] == "narration_alignment_required"
        # 12/11〜 全チャンネルで場面の番号の名前（さゆみさん「対応するシーンの番号を振って」）。JSON の参照も ZIP の中の名前
        assert payload["rows"][0]["asset"]["filename"] == "images/1.png"
        assert archive.read("images/1.png") == (d / original["filename"]).read_bytes()
        assert not [p for p in archive.namelist() if p.startswith("material_assets/")]
        assert [p for p in archive.namelist() if p.startswith("images/")] == ["images/1.png"]  # 継続（hold）の場面は画像を足さない
        sheet = list(csv.reader(io.StringIO(archive.read("採用素材.csv").decode("utf-8-sig"))))
        assert sheet[1][1:5] == ["1", "価格と供給の関係を見ます。", "image", "images/1.png"]
    (d / original["filename"]).write_bytes(b"changed")
    assert client.get("/materials/jobs/sample/download").status_code == 409


def test_local_flip_and_duplicate_request_do_not_overwrite(studio):
    client, headers, root = studio
    d, _, original = make_job(root)
    # Different pixels make a real flipped candidate, not a duplicate hash.
    image = Image.new("RGB", (32, 18), "blue")
    image.putpixel((0, 0), (255, 0, 0))
    image.save(d / "images" / "one.png")
    client.post("/api/material-jobs/sample/sync", headers=headers)
    original = store.load_library(d)["candidates"]["1"][-1]
    choose(d, original)
    body = {"request_id": "flip-test", "no": "1", "kind": "flip",
            "candidate_id": original["id"], "revision": str(store.load_library(d)["revision"])}
    response = client.post("/api/material-jobs/sample/variant", data=body, headers=headers)
    assert response.status_code == 200, response.text
    revision = response.get_json()["library"]["revision"]
    assert client.post("/api/material-jobs/sample/variant", data=body, headers=headers).status_code == 200
    lib = store.load_library(d)
    assert lib["revision"] == revision
    assert lib["selections"]["1"] == original["id"]
    assert lib["requests"]["flip-test"]["requested_images"] == 0


def test_generate_uses_frozen_style_and_keeps_selection(studio, monkeypatch):
    client, headers, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    calls = []
    def fake_generation(**kwargs):
        calls.append(kwargs)
        Image.new("RGB", (32, 18), "green").save(kwargs["output_dir"] / "two.png")
        return [{"success": True, "filename": "two.png"}]
    monkeypatch.setattr("generator.run_parallel_generation", fake_generation)
    body = {"request_id": "generate-test", "no": "1", "kind": "edit", "candidate_id": original["id"],
            "instruction": "図を大きく", "count": "1", "revision": "2"}
    response = client.post("/api/material-jobs/sample/variant", data=body, headers=headers)
    assert response.status_code == 200, response.text
    client.post("/api/material-jobs/sample/variant", data=body, headers=headers)
    assert len(calls) == 1
    assert "production_instructions" not in response.get_json()["library"]
    instructions = store.load_library(d)["production_instructions"]
    assert list(instructions) == ["generate-test"]
    assert instructions["generate-test"]["input"] == "図を大きく"
    assert instructions["generate-test"]["prompts"] == ["図を大きく"]
    assert "production_instructions" not in str(store.handoff(d))
    assert calls[0]["style_lock_text"] == "same flat drawing"
    assert calls[0]["edit_image_path"] == str((d / original["filename"]).resolve())
    assert not calls[0]["output_dir"].exists()
    assert not (d / "material_operations").exists()
    saved = store.load_library(d)["candidates"]["1"]
    assert len(saved) == 2
    for entry in saved:
        assert store.digest(d / entry["filename"]) == entry["sha256"]
    # 背景の色を選ぶ段落の番号も元の行から渡す（無いと1・2番目の色になっていた・2026-11-15）
    assert calls[0]["prompts"][0]["chapter_index"] == 1
    assert "block_index" in calls[0]["prompts"][0]
    # 手直しは依頼だけを元画像に当てる（2026-11-19 さゆみさん「指示していない部分まで変更される」）
    assert calls[0]["prompts"][0]["edit_mode"] == "instruction_only"
    assert calls[0]["prompts"][0]["edit_instruction"] == "図を大きく"
    assert store.load_library(d)["selections"]["1"] == original["id"]


def test_storage_warning_then_read_only_variants_before_any_writes(studio, monkeypatch):
    from types import SimpleNamespace
    client, headers, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    before = (d / "material_library.json").read_bytes()
    usage = SimpleNamespace(total=10_000_000_000, free=2_000_000_001)
    monkeypatch.setattr(store.shutil, "disk_usage", lambda path: usage)
    assert store.storage_status(d) == {"level": "ok", "message": ""}
    usage.free = 1_750_000_000
    for page in ("/materials", "/materials/jobs/sample"):
        assert "1.75 GB" in client.get(page, follow_redirects=True).text
    for url in ("/api/material-generation-board", "/api/material-jobs/sample"):
        status = client.get(url).get_json()["storage"]
        assert status["level"] == "low" and "1.75 GB" in status["message"]
    usage.free = store.MIN_VARIANT_FREE
    assert store.storage_status(d)["level"] == "low"
    usage.free -= 1
    monkeypatch.setattr(store, "sync_originals", lambda *a: pytest.fail("No imports when full"))
    saved = client.post("/api/material-jobs/sample/sync", headers=headers).get_json()
    assert saved["library"]["selections"]["1"] == original["id"]
    assert saved["storage"]["level"] == "full"
    for extra in ({}, {"X-Studio-Async": "1", "X-Studio-Operation": "blocked-variant-0001"}):
        response = client.post("/api/material-jobs/sample/variant", headers={**headers, **extra},
                               data={"request_id": "blocked-variant-0001", "kind": "generate", "no": "1", "revision": "2"})
        assert response.status_code == 507 and response.get_json() == store.CAPACITY_ERROR
    assert not (root / "operations" / "blocked-variant-0001.json").exists()
    assert (d / "material_library.json").read_bytes() == before
    assert not material_routes.ACTIVE
    def unavailable(path):
        raise OSError("private path")
    monkeypatch.setattr(store.shutil, "disk_usage", unavailable)
    status = store.storage_status(d)
    assert status["level"] == "unknown" and "private" not in status["message"]


@pytest.mark.parametrize("failure", ["upload", "snapshot", "receipt"])
def test_interrupted_upload_can_retry_manually_even_if_failure_receipt_does_not_fit(studio, monkeypatch, failure):
    from werkzeug.datastructures import FileStorage
    client, headers, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    def upload(key):
        image = io.BytesIO()
        Image.new("RGB", (32, 18), "orange").save(image, format="JPEG")
        image.seek(0)
        return client.post("/api/material-jobs/sample/variant", headers=headers, data={
            "request_id": key, "kind": "upload", "no": "1", "revision": "2", "image": (image, "source.jpeg")})
    def partial(source, target):
        Path(target).write_bytes(b"partial")
        raise OSError(errno.ENOSPC, "disk full")
    commit = store.commit_library
    def except_failure(d, lib, action, detail):
        if action == "operation_failed":
            raise OSError(errno.ENOSPC, "disk full")
        return commit(d, lib, action, detail)
    with monkeypatch.context() as limited:
        if failure == "snapshot":
            limited.setattr(store.shutil, "copyfile", partial)
        else:
            limited.setattr(FileStorage, "save", partial)
        if failure == "receipt":
            limited.setattr(store, "commit_library", except_failure)
        response = upload("interrupted-1")
    assert response.status_code == 507 and response.get_json() == store.CAPACITY_ERROR
    assert not material_routes.ACTIVE and not list(d.glob(".variant-*"))
    assert not list((d / "material_assets").glob("*.tmp"))
    before = (d / "material_library.json").read_bytes()
    if failure == "receipt":
        assert store.load_library(d)["requests"]["interrupted-1"]["status"] == "running"
    latest = client.get("/api/material-jobs/sample").get_json()["library"]
    assert latest["requests"]["interrupted-1"]["status"] == "failed"
    assert len(latest["candidates"]["1"]) == 1
    assert (d / "material_library.json").read_bytes() == before
    assert upload("retry-2").status_code == 200
    saved = store.load_library(d)
    assert saved["requests"]["interrupted-1"]["status"] == "failed"
    assert saved["requests"]["retry-2"]["status"] == "completed"
    assert saved["selections"]["1"] == original["id"]
    assert len(saved["candidates"]["1"]) == 2 and len(list(d.rglob("*.jpeg"))) == 1
    assert not list(d.glob(".variant-*"))
    assert store.digest(d / original["filename"]) == original["sha256"]


def test_image_worker_disk_full_is_reported_as_capacity_error(studio, monkeypatch):
    client, headers, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    monkeypatch.setattr("generator.run_parallel_generation", lambda **kwargs: [
        {"success": False, "error": material_routes.STORAGE_FULL}])
    res = client.post("/api/material-jobs/sample/variant", headers=headers, data={
        "request_id": "edit-no-space", "no": "1", "kind": "edit", "revision": "2",
        "candidate_id": original["id"], "instruction": "図を大きく"})
    assert res.status_code == 507 and res.get_json() == store.CAPACITY_ERROR
    lib = store.load_library(d)
    assert lib["requests"]["edit-no-space"]["status"] == "failed"
    assert lib["selections"]["1"] == original["id"] and not list(d.glob(".variant-*"))


def test_full_disk_at_registration_stops_before_image_generation(studio, monkeypatch):
    client, headers, root = studio
    d, _, candidate = make_job(root)
    choose(d, candidate)
    before = (d / "material_library.json").read_bytes()
    body = {"request_id": "disk-full-test", "revision": store.load_library(d)["revision"],
            "no": "1", "kind": "generate", "count": "1"}
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    monkeypatch.setattr("generator.run_parallel_generation", lambda **kw: pytest.fail("Unexpected generation"))

    def full_disk(*args):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(store, "commit_library", full_disk)
    response = client.post("/api/material-jobs/sample/variant", data=body, headers=headers)
    assert response.status_code == 507
    assert "空き容量" in response.get_json()["error"]
    assert (d / "material_library.json").read_bytes() == before
    assert not material_routes.ACTIVE


def test_generation_failure_preserves_and_never_auto_retries(studio, monkeypatch):
    client, headers, root = studio
    d, _, original = make_job(root)
    choose(d, original)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    calls = []
    def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("provider secret details")
    monkeypatch.setattr("generator.run_parallel_generation", fail)
    body = {"request_id": "failed-test", "no": "1", "kind": "generate", "revision": "2"}
    response = client.post("/api/material-jobs/sample/variant", data=body, headers=headers)
    assert response.status_code == 409
    assert "secret" not in response.text
    client.post("/api/material-jobs/sample/variant", data=body, headers=headers)
    assert len(calls) == 1
    assert store.load_library(d)["selections"]["1"] == original["id"]
    assert not material_routes.ACTIVE


def test_different_scenes_generate_while_selection_and_undo_remain_usable(studio, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    _, headers, root = studio
    d, _, original = make_job(root)
    initial = store.load_library(d)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    entered = {"parallel-one": threading.Event(), "parallel-two": threading.Event()}
    release = threading.Event()
    calls = []

    def generate(**kwargs):
        name = kwargs["output_dir"].name
        calls.append(name)
        entered[name].set()
        assert release.wait(10), "test did not release the generation"
        Image.new("RGB", (32, 18), "green").save(kwargs["output_dir"] / "new.png")
        return [{"success": True, "filename": "new.png"}]

    monkeypatch.setattr("generator.run_parallel_generation", generate)

    def submit(no, request_id):
        client = appmod.app.test_client()
        with client.session_transaction() as session:
            session.update(authenticated=True, material_csrf="offline-token")
        return client.post("/api/material-jobs/sample/variant", headers=headers, data={
            "request_id": request_id, "no": str(no), "kind": "generate", "revision": initial["revision"]})

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(submit, 1, "parallel-one")
        try:
            assert entered["parallel-one"].wait(5)
            assert material_routes.current_library(d)["requests"]["parallel-one"]["status"] == "running"
            assert submit(1, "duplicate-scene").status_code == 409
            second = pool.submit(submit, 2, "parallel-two")
            assert entered["parallel-two"].wait(5), "another scene must start without waiting for the first"
            selection = store.selection_change(d, {"selection_revision": initial["selection_revision"],
                "no": 1, "action": "select", "candidate_id": original["id"]})
            assert selection["selections"]["1"] == original["id"]
        finally:
            release.set()
        assert first.result().status_code == second.result().status_code == 200
    lib = store.load_library(d)
    assert sorted(calls) == ["parallel-one", "parallel-two"]
    assert len(lib["candidates"]["1"]) == 2 and len(lib["candidates"]["2"]) == 1
    assert lib["selections"]["1"] == original["id"]
    assert lib["selection_revision"] == selection["selection_revision"]
    with pytest.raises(ValueError, match="別の操作"):
        store.selection_change(d, {"selection_revision": initial["selection_revision"], "no": 1, "action": "clear"})
    undone = store.selection_change(d, {"selection_revision": selection["selection_revision"], "no": 1, "action": "undo"})
    assert not undone["selections"] and len(undone["candidates"]["1"]) == 2
    assert not material_routes.ACTIVE


def test_a_candidate_that_could_not_be_drawn_is_told(studio, monkeypatch):
    """2案を頼んで1案だけ描けた時、足りないことと理由を画面へ渡す（それまでは黙って1案だけ並んだ・2026-12-24）。"""
    import image_errors
    client, headers, root = studio
    d, _, _ = make_job(root)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    errors = {"one-of-two": "Request timed out.", "both": ""}

    def generate(**kwargs):
        name = kwargs["output_dir"].name
        out = [{"success": True, "filename": "1.png", "error": ""}, {"success": not errors[name], "filename": "2.png", "error": errors[name]}]
        for i, made in enumerate(out):
            if made["success"]:
                Image.new("RGB", (32, 18), (i * 90, 80, len(name))).save(kwargs["output_dir"] / made["filename"])
        return out
    monkeypatch.setattr("generator.run_parallel_generation", generate)
    for name, made in (("one-of-two", 1), ("both", 2)):
        result = client.post("/api/material-jobs/sample/variant", headers=headers, data={
            "request_id": name, "no": "1", "kind": "generate", "count": "2", "revision": store.load_library(d)["revision"]})
        assert result.status_code == 200, result.text
        request = client.get("/api/material-jobs/sample").get_json()["library"]["requests"][name]
        assert (request["status"], request["created_images"]) == ("completed", made)
        assert request.get("shortfall") == ("1案は描けませんでした。" + image_errors.plain(errors[name]) if errors[name] else None)


def test_a_new_picture_follows_the_plan_of_the_scene(studio, monkeypatch):
    """設計のある場面の「新しく作る」は、設計と人の依頼で描く。設計の無い場面と種類を変えた作り直しは、これまでどおり。"""
    import generator
    import scene_plan
    client, headers, root = studio
    d, _, original = make_job(root)
    snapshot = store.read(d / "rows_progress.json")
    snapshot["rows"][0].update(prompt="Two bags. Left 「値上げ前」.", allowed_terms=["値上げ前"],
                               diagram_blueprint={"plan": 1, "point": "量が減る", "labels": ["値上げ前"]})
    store.save(d / "rows_progress.json", snapshot)
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    drawn = {}

    def generate(**kwargs):
        name = kwargs["output_dir"].name
        drawn[name] = kwargs["prompts"]
        for p in kwargs["prompts"]:
            Image.new("RGB", (32, 18), (p["index"] * 60, 80, len(name))).save(kwargs["output_dir"] / f"{p['index']}.png")
        return [{"success": True, "filename": f"{p['index']}.png", "error": ""} for p in kwargs["prompts"]]
    monkeypatch.setattr("generator.run_parallel_generation", generate)

    def new(name, **body):
        result = client.post("/api/material-jobs/sample/variant", headers=headers, data={
            "request_id": name, "kind": "generate", "revision": store.load_library(d)["revision"], **body})
        assert result.status_code == 200, result.text
        return drawn[name]

    first, second = new("planned-two", no="1", count="2", instruction="右の袋だけを大きく")
    assert first["prompt"].startswith("Two bags.") and "3-5 connected" not in first["prompt"] and first["prompt"] != second["prompt"]
    assert "Editor request" in first["prompt"] and first["prompt"].endswith("右の袋だけを大きく")
    assert first["allowed_terms"] == ["値上げ前"] and scene_plan.is_planned(first)
    full = generator._build_full_prompt(first["prompt"], first["type"], first["allowed_terms"], style_lock="x", planned=True)
    assert "1. 「値上げ前」" in full and 'unless an "Editor request" asks for it' in full
    unplanned, = new("no-plan", no="2")
    assert "Source sentence: 前の図を見ながら続けます。" in unplanned["prompt"] and not scene_plan.is_planned(unplanned)
    other, = new("other-type", no="1", target_type="illustration", candidate_id=original["id"])
    assert "Source sentence:" in other["prompt"] and not scene_plan.is_planned(other)


def test_old_library_and_undo_migrate_without_rewriting_on_read(studio):
    _, _, root = studio
    d, _, original = make_job(root)
    lib = choose(d, original)
    lib.pop("selection_revision")
    store.save(d / "material_library.json", lib)
    previous = store.read(d / "material_previous.json")
    previous.pop("after_selection_revision")
    store.save(d / "material_previous.json", previous)
    before = (d / "material_library.json").read_bytes()
    loaded = store.load_library(d)
    assert loaded["selection_revision"] == lib["revision"]
    assert (d / "material_library.json").read_bytes() == before
    store.selection_change(d, {"selection_revision": loaded["selection_revision"], "no": 1, "action": "undo"})
    assert not store.load_library(d)["selections"]


def test_start_binds_project_and_freezes_effective_settings(studio, monkeypatch):
    client, _, root = studio
    project = store.create_project(root, "economy", "引き継ぐ案件", {"provider": "gpt-image", "style_lock": True})
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    launched = []
    class FakeThread:
        def __init__(self, **kwargs): launched.append(kwargs)
        def start(self): pass
    monkeypatch.setattr(appmod.threading, "Thread", FakeThread)
    body = {"channel_id": "keizai", "project_id": project["project_id"], "provider": "gpt-image",
            "manuscript_text": "試験用の原稿です。" * 20, "worldview_mode": "on", "worldview_desc": "saved drawing"}
    response = client.post("/start", data=body)
    assert response.status_code == 200, response.text
    job_id = response.get_json()["job_id"]
    context = store.read(root / "output" / job_id / "material_context.json")
    assert context["project_id"] == project["project_id"]
    assert context["generation_settings"]["worldview_desc"] == "saved drawing"
    assert context["generation_settings"]["openai_quality"] == "medium"
    assert launched[0]["kwargs"]["profile_override"] == project["profile"]
    assert client.post("/start", data={**body, "channel_id": "roshia"}).status_code == 409


@pytest.mark.parametrize("channel_id", store.CHANNELS)
def test_new_flare_projects_default_to_high_across_channels(studio, monkeypatch, channel_id):
    client, headers, root = studio
    monkeypatch.setattr(appmod, "resolve_channel_keys", lambda _: {"openai": "test", "gemini": "test", "anthropic": ""})
    monkeypatch.setattr(appmod.threading.Thread, "start", lambda _: None)
    created = client.post("/api/material-projects", json={"channel_id": channel_id, "title": "画像品質の確認"},
                          headers=headers)
    project = created.get_json()["project"]
    form = {"channel_id": project["source_channel_id"], "project_id": project["project_id"],
            "provider": project["profile"]["provider"], "manuscript_text": "調査用の原稿です。" * 20}
    for settings, expected in [({}, "high"), ({"openai_model": "gpt-image-2.5-flare"}, "medium"),
                               ({"openai_model": "gpt-image-2.6-sunburst"}, "medium"),
                               ({"openai_quality": "low"}, "low"), ({"openai_quality": "medium"}, "medium")]:
        response = client.post("/start", data={**form, **settings})
        assert response.status_code == 200, response.text
        job = root / "output" / response.get_json()["job_id"]
        assert store.read(job / "job.json")["openai_quality"] == expected
        assert store.read(job / "material_context.json")["generation_settings"]["openai_quality"] == expected


def test_new_studio_does_not_force_hold_scenes_into_images():
    pipeline = object.__new__(SentencePipeline)
    pipeline.coverage_mode = "scene"
    pipeline.beat_mode = True
    assert pipeline._force_high_coverage_images([{"no": 1, "display": "hold"}], []) == 0
def legacy_job(root, name, status="completed", channel="keizai", updated="2026-10-01T01:00:00Z"):
    d = root / "output" / name
    d.mkdir()
    store.save(d / "job.json", {"status": status, "channel_id": channel, "title_override": name + "の原稿",
                               "updated_at": updated, "generated": 3})
    if status == "completed":
        store.save(d / "manifest.json", {"channel_id": channel, "title": name + "の完成原稿",
                                       "generated": 3, "total_sentences": 8})
    else:
        (d / "manuscript.txt").write_text("保存された原稿です。" * 100, encoding="utf-8")
    return d


def test_history_includes_legacy_scoped_sorted_and_read_only(studio):
    import material_history
    client, _, root = studio
    legacy_job(root, "older")
    legacy_job(root, "stopped", "error", updated="2026-10-02T02:00:00Z")
    legacy_job(root, "other-channel", channel="roshia")
    legacy_job(root, "scene_fix_old")
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    history = material_history.index(appmod, "economy")
    assert [j["id"] for j in history["jobs"]] == ["stopped", "older"]
    assert history["jobs"][0]["href"] == "/progress/stopped"
    assert history["jobs"][0]["date"] == "2026/10/02 11:00"
    assert history["jobs"][0]["resumable"]
    assert history["jobs"][1]["href"] == "/materials/jobs/older"
    assert not history["jobs"][1]["resumable"]
    html = client.get("/materials?channel=economy").text
    assert 'data-job="older"' in html and "other-channel" not in html and "scene_fix_old" not in html
    assert "stoppedの原稿" in html and "従来のセンテンス" in html
    assert before == {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_studio_history_preserves_selection_and_does_not_duplicate_project_jobs(studio):
    import material_history
    client, _, root = studio
    d, p, original = make_job(root)
    choose(d, original)
    history = material_history.index(appmod, "economy")
    assert len(history["jobs"]) == 1 and not history["drafts"]
    assert history["jobs"][0]["selected"] == 1
    assert history["jobs"][0]["source_label"] == "素材スタジオ"
    html = client.get("/materials?channel=economy").text
    assert html.count('data-job="sample"') == 1
    assert p["project_id"] in html and "同じ案件に原稿を追加" in html
    assert store.load_library(d)["selections"]["1"] == original["id"]


def test_unreadable_history_keeps_other_jobs_and_missing_jobs_keep_project(studio):
    import material_history
    client, _, root = studio
    legacy_job(root, "valid")
    broken = legacy_job(root, "broken")
    (broken / "job.json").write_text("{updating", encoding="utf-8")
    store.save(root / "material_projects" / "bad.json", [])
    project = store.create_project(root, "economy", "原稿待ちの案件", {})
    missing = store.create_project(root, "economy", "保存された案件", {})
    missing["jobs"] = ["removed-job"]
    store.save(store.project_file(root, missing["project_id"]), missing)
    history = material_history.index(appmod, "economy")
    assert history["warning"] and len(history["jobs"]) == 2
    item = next(j for j in history["jobs"] if j["id"] == "broken")
    assert item["status"] == "unknown" and not item["resumable"]
    assert {p["project_id"] for p in history["drafts"]} == {project["project_id"], missing["project_id"]}
    response = client.get("/materials?channel=economy")
    assert response.status_code == 200 and "一部の制作記録" in response.text
    assert "/materials/jobs/removed-job" not in response.text


def test_only_a_project_without_any_job_can_be_removed(studio):
    """「原稿を入れる案件」の削除（2026-12-22 社長「枠も消せるようにして」）。素材のある案件は消せない。"""
    import material_history
    client, headers, root = studio
    d, used, _ = make_job(root)
    empty = store.create_project(root, "economy", "試験の枠", {"style_lock": True}, "https://trello.com/c/AbCd1234")
    other = store.create_project(root, "economy", "残す枠", {})
    url = "/api/material-projects/"
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert client.delete(url + empty["project_id"]).status_code == 403  # 画面からの操作だけ
    refused = client.delete(url + used["project_id"], headers=headers)
    assert refused.status_code == 409 and "制作した回が残っている" in refused.get_json()["error"]
    for bad in ("nothing", "..%2Foutput", "ms-"):
        assert client.delete(url + bad, headers=headers).status_code in (404, 409)
    assert before == {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    html = client.get("/materials?channel=economy").text
    assert html.count("remove-project") == 2 and f'data-project-id="{used["project_id"]}"' not in html
    assert client.delete(url + empty["project_id"], headers=headers).get_json()["ok"] is True
    assert [p["project_id"] for p in material_history.index(appmod, "economy")["drafts"]] == [other["project_id"]]
    kept = root / "material_projects" / "removed" / (empty["project_id"] + ".json")
    assert store.read(kept) == empty  # 控えから戻せる
    assert client.delete(url + empty["project_id"], headers=headers).status_code == 409
    again = store.create_project(root, "economy", "作り直し", {}, "https://trello.com/c/AbCd1234")
    assert again["title"] == "作り直し" and again["jobs"] == []  # 同じカードから、また始められる


def test_a_project_can_be_removed_after_its_jobs_are_deleted_but_not_while_archived(studio):
    import material_history
    import shutil
    client, headers, root = studio
    d, project, _ = make_job(root, name="20260801_121314_abcdef")
    url = "/api/material-projects/" + project["project_id"]
    marker = material_history.production_history.marker(d)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")  # 一覧から隠した回。素材はまだある
    draft = material_history.index(appmod, "economy")["drafts"][0]
    assert draft["missing_jobs"] and not draft["removable"]
    assert "remove-project" not in client.get("/materials?channel=economy").text
    assert client.delete(url, headers=headers).status_code == 409
    marker.unlink()
    shutil.rmtree(d)
    assert material_history.index(appmod, "economy")["drafts"][0]["removable"]
    assert client.delete(url, headers=headers).status_code == 200
    assert not material_history.index(appmod, "economy")["drafts"]


def test_starting_a_job_while_its_project_is_removed_leaves_no_broken_job(studio, monkeypatch):
    client, headers, root = studio
    project = store.create_project(root, "economy", "同時に消えた枠", appmod.get_channel("keizai")["defaults"])
    bind = store.bind_job
    monkeypatch.setattr(store, "bind_job", lambda *a: (store.remove_project(root, project["project_id"]), bind(*a))[1])
    monkeypatch.setattr(appmod, "resolve_channel_keys", lambda ch: {"gemini": "dummy", "openai": "dummy"})
    monkeypatch.setattr(appmod.threading, "Thread", lambda *a, **k: pytest.fail("生成を始めない"))
    response = client.post("/start", headers=headers, data={
        "channel_id": "keizai", "project_id": project["project_id"], "manuscript_text": "価格の話です。" * 20})
    assert response.status_code == 409 and "削除されました" in response.get_json()["error"]
    assert not list(appmod.OUTPUT_DIR.iterdir())


def test_history_keeps_jobs_beyond_old_thirty_item_limit(studio):
    import material_history
    client, _, root = studio
    for i in range(35):
        legacy_job(root, "job-" + str(i).zfill(2))
    history = material_history.index(appmod, "economy")
    assert len(history["jobs"]) == 35
    html = client.get("/materials?channel=economy").text
    assert html.count('class="job-row"') == 35
    assert "history-search" in html and "history-more" in html


def test_card_returns_to_recent_stage_and_skips_missing_job(studio):
    client, _, root = studio
    project = store.create_project(root, "economy", "同じ案件", {}, "https://trello.com/c/Card1234")
    complete = legacy_job(root, "complete")
    pending = legacy_job(root, "pending", "queued", updated="2030-10-02T01:00:00Z")
    store.bind_job(root, complete, project)
    store.bind_job(root, pending, project)
    project = store.get_project(root, project["project_id"])
    project["jobs"].append("does-not-exist")
    store.save(store.project_file(root, project["project_id"]), project)
    response = client.get("/materials?channel=economy&trello=https://trello.com/c/Card1234")
    assert response.status_code == 302 and response.headers["Location"] == "/progress/pending"


def test_resume_is_explicit_csrf_protected_and_refuses_active_jobs(studio, monkeypatch):
    client, headers, root = studio
    legacy_job(root, "stopped", "error")
    calls = []
    def resume(job_id):
        calls.append(job_id)
        return appmod.jsonify(ok=True, redirect="/progress/" + job_id)
    monkeypatch.setattr(appmod, "api_resume", resume)
    client.get("/materials?channel=economy")
    assert not calls
    assert client.post("/api/material-jobs/stopped/resume").status_code == 403
    assert not calls
    assert client.post("/api/material-jobs/stopped/resume", headers=headers).status_code == 200
    assert calls == ["stopped"]
    for status in ("running", "queued", "completed", "unknown"):
        legacy_job(root, status, status)
        assert client.post("/api/material-jobs/" + status + "/resume", headers=headers).status_code == 409
    assert calls == ["stopped"]


def test_existing_logos_are_served_in_channel_entry(studio):
    client, _, _ = studio
    html = client.get("/materials").text
    assert '/static/channel-logos/roshia.png' in html and '/static/channel-logos/keizai.png' in html
    assert "channel-logos/china" not in html
    for name in ("roshia", "keizai"):
        response = client.get("/static/channel-logos/" + name + ".png")
        assert response.status_code == 200
        assert Image.open(io.BytesIO(response.data)).size == (320, 320)
