"""No external services. Exercise the same start, resume, history and editor contracts as staff."""
import io
import json
import zipfile
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import channel_diagrams
import diagram_production as prod
import material_store as store
from test_materials import studio


def form(source, **values):
    return dict({"studio_mode": "diagram", "channel_id": source,
                 "manuscript_text": "手元に残る金額を図で説明します。元の金額と手数料を比較します。国境を越えて隣の国に送金します。" * 4,
                 "target_count": "2", "candidate_mode": "mixed", "title": "手数料の図解",
                 "worldview_desc": "stale setting", "worldview_mode": "on", "provider": "invalid",
                 "user_instructions": "wrong channel", "extra_instructions": "右向きの矢印を使う"}, **values)


def isolate(monkeypatch):
    for prefix in ("OTONA", "KEIZAI", "CHINA", "SEIKOU", "ROSHIA"):
        monkeypatch.setenv(prefix + "_OPENAI_API_KEY", "fake-" + prefix)
        monkeypatch.setenv(prefix + "_GEMINI_API_KEY", "fake-gemini-" + prefix)
    queue = []
    monkeypatch.setattr(app, "threading", SimpleNamespace(
        Thread=lambda **kw: SimpleNamespace(start=lambda: queue.append((kw["args"], kw.get("kwargs", {}))))))
    return queue


@pytest.mark.parametrize("channel", list(store.CHANNELS))
def test_home_and_setup(studio, channel, monkeypatch):
    client, _, root = studio
    isolate(monkeypatch)
    source = store.CHANNELS[channel]["source_id"]
    panel = client.get("/materials?channel=" + channel)
    assert panel.status_code == 200
    assert 'name="studio_mode" value="diagram"' in panel.text
    assert '図解モードで新しく作る' in client.get("/?channel_id=" + source).text
    if channel != "russia":
        url = "/materials/diagram?channel=" + channel
        assert 'href="' + url + '"' in panel.text
        assert 'href="' + url + '"' in client.get("/materials/guide?channel=" + channel).text
        setup = client.get(url)
        assert setup.status_code == 200 and 'name="channel_id" value="' + source + '"' in setup.text
        assert "ロシア解体新書" not in setup.text and "fake-" not in setup.text and "<iframe" not in setup.text
        assert "このチャンネルで新しく" in client.get("/materials/diagram/history?channel=" + channel).text
    assert not (root / "material_projects").exists()
    assert not list((root / "output").iterdir())


def set_home(monkeypatch, value):
    """ロシアの標準の図解を作る場所を、この試験の間だけ決める（"zukai"＝図解スタジオ・"materials"＝素材スタジオ）。"""
    config = dict(app.get_channel("roshia"), diagram_home=value)
    monkeypatch.setattr(app, "get_channel", lambda name, real=app.get_channel: config if name == "roshia" else real(name))
    return config


def test_wrong_channel_style_and_credentials_never_fall_back(studio, monkeypatch):
    client, headers, root = studio
    set_home(monkeypatch, "zukai")  # 切の時は、ロシアの標準の図解を素材スタジオで作らせない
    queue = isolate(monkeypatch)
    monkeypatch.delenv("CHINA_OPENAI_API_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-common")
    state = channel_diagrams.readiness(app)
    assert "china=setup" in state and state.count("=ready") == 4 and "fake-" not in state
    assert "未接続" in client.get("/materials/diagram?channel=china").text
    assert client.get("/materials/diagram?channel=unknown").status_code == 409
    assert client.post("/start", data=form("otona")).status_code == 403
    for body in (form("otona", style_id="sozai_classic"), form("otona", target_count="4"),
                 form("otona", candidate_mode="x"), form("china"), form("default"), form("roshia")):
        assert client.post("/start", data=body, headers=headers).status_code == 409
    assert not queue and not list((root / "output").iterdir())
    project = store.create_project(root, "economy", "test", app.get_channel("keizai")["defaults"],
                                   "https://trello.com/c/abc34567")
    for option in ({"project_id": project["project_id"]}, {"card": "abc34567"}):
        assert client.get("/materials/diagram", query_string=dict(option, channel="otona")).status_code == 409
        assert client.post("/start", data=form("otona", **option), headers=headers).status_code == 409
    assert not queue


def fake_generation(monkeypatch, *, map_only=False):
    calls = []
    def select(system, payload, **kw):
        assert kw["allow_fallback"] is False
        items = [{"no": 1, "type": "map" if map_only else "diagram"},
                 {"no": 1, "type": "diagram"}, {"no": 2000, "type": "diagram"},
                 {"no": 2, "type": "map"}, {"no": 3, "type": "diagram"}]
        return json.dumps({"items": items}), {}
    def design(client, rows, **kw):
        assert "右向きの矢印" in kw["user_instructions"]
        return [dict(row, prompt="test", character=True) for row in rows]
    def generate(**kw):
        calls.append(kw)
        for item in kw["prompts"]:
            Image.new("RGB", (16, 9), (20, item["index"] * 30, 60)).save(kw["output_dir"] / (str(item["index"]) + ".png"))
    def draw(sentence, path, **kw):
        Image.new("RGB", (16, 9), (30, 40, 10)).save(path)
    monkeypatch.setattr(prod.subscription_runtime, "generate", select)
    monkeypatch.setattr(prod.prompter, "generate_all_prompts", design)
    monkeypatch.setattr(prod.generator, "run_parallel_generation", generate)
    monkeypatch.setattr(prod.russia_materials, "make_map", draw)
    return calls

@pytest.mark.parametrize("source,style,marker,reference", [
    ("otona", "tv_standard", "OTONA_TV_V1", ""),
    ("otona", "suasi_explainer", "OTONA_SUASI_B_V1", "suasi-good-original.png"),
    ("keizai", "", "CHANNEL WORLD", "keizai_professor.png"),
    ("seikou", "", "ART STYLE", ""),
    ("roshia", "sozai_classic", "ART STYLE", ""),
    ("china", "", "", ""),
])
def test_native_end_to_end(studio, monkeypatch, source, style, marker, reference):
    client, headers, root = studio
    queue = isolate(monkeypatch)
    calls = fake_generation(monkeypatch)
    response = client.post("/start", headers=headers, data=form(source, style_id=style))
    assert response.status_code == 200, response.text
    job = response.json["job_id"]
    d = root / "output" / job
    args, kw = queue[0]
    app._run_pipeline_body(*args, **kw)
    assert store.read(d / "job.json")["status"] == "completed"
    ch = store.channel(source)
    ctx = store.read(d / "material_context.json")
    assert ctx["source_channel_id"] == source and "fake-" not in json.dumps(ctx)
    assert ctx["generation_settings"]["diagram_options"]["channel"] == ch["id"]
    assert "wrong channel" not in ctx["generation_settings"]["user_instructions"]
    assert ctx["profile"].get("style_id", "") == style
    assert marker in ctx["generation_settings"]["worldview_desc"]
    assert "stale setting" not in ctx["generation_settings"]["worldview_desc"]
    assert store.read(d / "manifest.json")["images_saved"] == 3
    assert [t["index"] for c in calls for t in c["prompts"]] == [1, 3]
    for c in calls:
        assert c["channel_id"] == source
        assert c["openai_api_key"] == "fake-" + app.get_channel(source)["api_env_prefix"]
        assert Path(c["reference_image_path"]).name == reference
    assert job in client.get("/materials/diagram/history?channel=" + ch["id"] +
                             ("&style_id=sozai_classic" if source == "roshia" else "")).text
    other = "otona" if source != "otona" else "economy"
    assert job not in client.get("/materials/diagram/history?channel=" + other).text
    lib = store.load_library(d)
    assert store.sync_originals(d, lib) == 3 and store.sync_originals(d, lib) == 0
    assert [v["route"] for v in lib["candidates"]["1"]] == ["diagram", "illustration"]
    assert len(lib["candidates"]["2"]) == 1
    assert client.get("/materials/jobs/" + job).status_code == 200
    endpoint = "/api/material-jobs/" + job
    result = client.post(endpoint + "/sync", headers=headers)
    assert result.status_code == 200
    for no, action, idx in ((1, "select", 0), (1, "append", 1), (2, "select", 0)):
        lib = store.load_library(d)
        result = client.post(endpoint + "/selection", headers=headers, json={
            "no": no, "revision": lib["revision"], "action": action,
            "candidate_id": lib["candidates"][str(no)][idx]["id"]})
        assert result.status_code == 200
    hand = store.handoff(d)
    result = client.post(endpoint + "/export", headers=headers, json={
        "revision": hand["material_revision"], "selection_hash": hand["selection_hash"]})
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
        for exported, original in (("1", "1"), ("1-2", "3"), ("2", "2")):
            assert archive.read("images/" + exported + ".png") == (d / "images" / (original + ".png")).read_bytes()
    result.close()
    # An interruption after saving all the images must never bill for those images again.
    (d / "manifest.json").unlink()
    args, error = app._build_resume_args(job)
    assert not error
    calls.clear()
    app._run_pipeline_body(*args)
    assert not calls and store.read(d / "manifest.json")["images_saved"] == 3


@pytest.mark.parametrize("source,style", [("otona", "tv_standard"), ("keizai", ""), ("seikou", ""), ("china", ""), ("roshia", "sozai_classic")])
def test_the_progress_page_still_changes_a_picture_to_another_kind(studio, monkeypatch, source, style):
    """図解モードの回も、進み具合の画面から、種類を替える・設計を直す・使わないにする、を今までどおりできる。"""
    client, headers, root = studio
    queue = isolate(monkeypatch)
    calls = fake_generation(monkeypatch)
    job = client.post("/start", headers=headers, data=form(source, style_id=style)).json["job_id"]
    d = root / "output" / job
    args, kw = queue[0]
    app._run_pipeline_body(*args, **kw)
    monkeypatch.setattr("prompter.generate_all_prompts", lambda client, rows, **kw: [dict(row, prompt="new", character=False) for row in rows])
    monkeypatch.setattr("generator.run_parallel_generation", lambda **kw: calls.append(kw) or [
        {"success": True, "filename": Path(kw["edit_image_path"]).name if kw["edit_image_path"] else "1.png"}])
    monkeypatch.setattr("utils.get_anthropic_client", lambda key: None)
    assert 'data-diagram-mode="1"' in client.get("/progress/" + job).text
    path = f"/api/regenerate/{job}/1"
    before = {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
    # 何も選ばない再生成には、描き直す指示文が無い。描けている絵に失敗の印を付けず、直す画面を案内する
    for body in ({}, {"extra_instruction": "矢印を太く"}, {"diagram_edit": "0"}):
        answer = client.post(path, data=body)
        assert answer.status_code == 409 and "候補を比較・採用する" in answer.json["error"]
    assert {p: p.read_bytes() for p in d.rglob("*") if p.is_file()} == before
    for body, route in (({"force_route": "illustration"}, "illustration"), ({"force_route": "realphoto"}, "realphoto"),
                        ({"force_route": "diagram"}, "diagram"),
                        ({"diagram_edit": "1", "diagram_structure": "timeline", "diagram_labels": "元の金額、手数料"}, "diagram")):
        calls.clear()
        answer = client.post(path, data=body)
        assert answer.status_code == 200 and answer.json["route"] == route, (body, answer.text)
        (call,), (item,) = calls, calls[0]["prompts"]
        assert (call["channel_id"], item["index"], item["type"]) == (source, 1, route)
    assert item["allowed_terms"] == ["元の金額", "手数料"] and "timeline" in item["prompt"]
    assert client.post(path, data={"force_route": "skip"}).json["skipped"] is True


def test_no_paid_substitution_when_geodata_fails(studio, monkeypatch):
    client, headers, root = studio
    queue = isolate(monkeypatch)
    calls = fake_generation(monkeypatch, map_only=True)
    def no_map(*a, **kw):
        raise prod.russia_materials.MapUnavailable("場所を特定できません")
    monkeypatch.setattr(prod.russia_materials, "make_map", no_map)
    response = client.post("/start", headers=headers, data=form("otona"))
    args, kw = queue[0]
    app._run_pipeline_body(*args, **kw)
    manifest = store.read(root / "output" / response.json["job_id"] / "manifest.json")
    assert not calls and manifest["images_saved"] == 0 and manifest["failed"] == 2


def test_existing_card_and_resume_keep_saved_style(studio, monkeypatch):
    client, headers, root = studio
    queue = isolate(monkeypatch)
    calls = fake_generation(monkeypatch)
    saved = channel_diagrams.resolve_style(app.get_channel("otona"), "suasi_explainer")
    sub = store.create_project(root, "otona", "既存の解説", saved, "https://trello.com/c/Diagrams")
    page = client.get("/materials/diagram?channel=otona&card=Diagrams")
    assert 'name="style_id" value="suasi_explainer"' in page.text and sub["project_id"] in page.text
    response = client.post("/start", headers=headers, data=form("otona", card="Diagrams"))
    job = response.json["job_id"]
    d = root / "output" / job
    args, kw = queue[0]
    app._run_pipeline_body(*args, **kw)
    assert store.read(d / "material_context.json")["project_id"] == sub["project_id"]
    assert len(list((root / "material_projects").glob("*.json"))) == 1
    (d / "manifest.json").unlink()
    (d / "images" / "3.png").unlink()
    calls.clear()
    args, error = app._build_resume_args(job)
    assert not error
    app._run_pipeline_body(*args)
    assert [t["index"] for c in calls for t in c["prompts"]] == [3]
    assert calls[0]["reference_image_path"].endswith("suasi-good-original.png")
    assert store.read(d / "manifest.json")["images_saved"] == 3


def test_storage_and_cancel_stop_before_images(studio, monkeypatch):
    client, headers, root = studio
    queue = isolate(monkeypatch)
    calls = fake_generation(monkeypatch)
    response = client.post("/start", headers=headers, data=form("otona", candidate_mode="pair"))
    d = root / "output" / response.json["job_id"]
    args, kw = queue[0]
    prod.job_control.request(d)
    try:
        app._run_pipeline_body(*args, **kw)
        assert not calls and not (d / "manifest.json").exists()
    finally:
        prod.job_control.clear(d)
    monkeypatch.setattr(store, "storage_status", lambda _: {"level": "full"})
    assert client.post("/start", headers=headers, data=form("otona")).status_code == 409
    assert len(queue) == 1


def test_the_plan_is_not_kept_when_the_ai_gives_no_answers(studio, monkeypatch):
    """計画を保存してから止めると、再開しても簡易の指示文のまま描いていた（2026-12-23）。"""
    client, headers, root = studio
    queue = isolate(monkeypatch)
    calls = fake_generation(monkeypatch)
    normal = prod.prompter.generate_all_prompts
    d = root / "output" / client.post("/start", headers=headers, data=form("otona")).json["job_id"]
    args, kw = queue[0]
    with monkeypatch.context() as patch:
        def silent(client, rows, stats=None, **k):
            stats["unanswered"] = len(rows)
            return normal(client, rows, **k)
        patch.setattr(prod.prompter, "generate_all_prompts", silent)
        app._run_pipeline_body(*args, **kw)
    assert store.read(d / "job.json")["status"] == "error" and not calls and not (d / "diagram_plan.json").exists()
    assert "図解の設計のAIが応答しなかった" in store.read(d / "job.json")["message"]
    args, error = app._build_resume_args(d.name)
    assert not error
    app._run_pipeline_body(*args)
    assert store.read(d / "job.json")["status"] == "completed" and calls


def test_it_does_not_finish_when_the_disk_fills_up_on_the_last_picture(studio, monkeypatch):
    client, headers, root = studio
    queue = isolate(monkeypatch)
    fake_generation(monkeypatch)
    monkeypatch.setattr(prod.generator, "run_parallel_generation", lambda **kw: [
        {"index": item["index"], "success": False, "filename": None, "error": "画像の保存先に空き容量がありません"} for item in kw["prompts"]])
    d = root / "output" / client.post("/start", headers=headers, data=form("otona")).json["job_id"]
    args, kw = queue[0]
    app._run_pipeline_body(*args, **kw)
    state = store.read(d / "job.json")
    assert state["status"] == "error" and "空きが無くなった" in state["message"] and not (d / "manifest.json").exists()
