"""候補づくりの失敗の理由・最初の版からの直し・絵の無い場面・書き出しの間の待ち・更新待ちの間の保存（2026-12-23）。"""
import io
import json
import threading
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image, ImageCms

import generator
import image_errors
import material_photo
import material_routes
import material_store as store
from deploy_guard import DeployGuard
from test_deploy_guard import SHA, guard, request  # noqa: F401
from test_materials import choose, make_job, studio  # noqa: F401
from test_russia_materials import post


@pytest.mark.parametrize("raw,expected", [
    ("safety blocked: finish_reason=SAFETY", "安全の決まり"),
    ("content policy blocked: rejected", "安全の決まり"),
    ("text only: I can't draw this", "絵を返しませんでした"),
    ("neither b64_json nor url in response", "絵を返しませんでした"),
    ("timeout (> 240s)", "時間内に届きません"),
    ("処理全体の時間上限により打ち切りました", "時間内に届きません"),
    ("429 RESOURCE_EXHAUSTED", "混み合っている"),
    ("Error code: 429 - insufficient_quota", "上限に達しています"),
    ("invalid OpenAI API key: 401", "社長に知らせて"),
    ("503 UNAVAILABLE", "通信が途切れ"),
    ("KeyError: 'x'", "もう一度お試しください"),
    ("", "もう一度お試しください"),
    ("すあし社長の原画配置に失敗: 位置", "すあし社長の原画配置に失敗: 位置"),
])
def test_failure_text_tells_the_editor_what_to_do(raw, expected):
    text = image_errors.plain(raw)
    assert expected in text
    assert image_errors.shown_row({"no": 1, "error": raw}).get("error") == (text if raw else raw)


@pytest.fixture
def painter(studio, monkeypatch):  # noqa: F811
    """外へ出ない画像づくり。results に入れた失敗の文を先に返し、無くなったら1枚描く。"""
    client, headers, root = studio
    for name in ("KEIZAI", "ROSHIA"):
        for key in ("OPENAI", "GEMINI"):
            monkeypatch.setenv(f"{name}_{key}_API_KEY", "offline-test")
    calls, errors = [], []

    def draw(**options):
        calls.append(options)
        if errors:
            return [{"success": False, "filename": None, "error": errors.pop(0)}]
        with Image.new("RGB", (32, 18), (9 * len(calls) % 255, 60, 90)) as image:
            image.paste("white", (0, 0, 8, 18))  # 左右で違う絵（反転すると別の画像になる）
            image.save(options["output_dir"] / "one.png")
        return [{"success": True, "filename": "one.png"}]

    monkeypatch.setattr(generator, "run_parallel_generation", draw)
    return client, headers, root, calls, errors


def latest(client, job):
    return client.get(f"/api/material-jobs/{job.name}").json


def test_failure_keeps_the_reason_and_instruction_until_the_next_success(painter):
    client, headers, root, calls, errors = painter
    job, _, original = make_job(root)
    errors.append("safety blocked: person")
    failed = post(client, headers, job, original, "failed-edit-000001", "edit", instruction="会社員に変える")
    assert failed.status_code == 409 and "安全の決まり" in failed.json["error"] and "元の画像と採用は、そのまま" in failed.json["error"]
    view = latest(client, job)["failures"]["1"]
    assert view["instruction"] == "会社員に変える" and view["candidate_id"] == original["id"] and view["kind"] == "edit"
    assert "安全の決まり" in view["error"]
    assert "production_instructions" not in latest(client, job)["library"]
    assert post(client, headers, job, original, "second-edit-000001", "edit", instruction="会社員に変える").status_code == 200
    assert latest(client, job)["failures"] == {}


def test_interrupted_and_old_failures(painter):
    client, _, root, _, _ = painter
    job, _, _ = make_job(root)
    lib = store.load_library(job)
    stamp = lambda hours: (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    lib["requests"] = {"a" * 20: {"status": "failed", "interrupted": True, "kind": "generate", "no": "1", "started_at": stamp(1), "finished_at": stamp(1)},
                       "b" * 20: {"status": "failed", "kind": "generate", "no": "2", "started_at": stamp(30), "finished_at": stamp(30)},
                       "auto-" + "c" * 20: {"status": "failed", "kind": "auto_fix", "no": "3", "started_at": stamp(1), "finished_at": stamp(1)}}
    store.save(job / "material_library.json", lib)
    failures = latest(client, job)["failures"]
    assert set(failures) == {"1"} and "再起動で途中で止まりました" in failures["1"]["error"]


def test_a_chosen_type_works_on_a_scene_without_any_candidate(painter):
    client, headers, root, calls, _ = painter
    job, _, _ = make_job(root)
    body = dict(no=3, kind="generate", candidate_id="", request_id="first-image-0000001", target_type="illustration",
                count="1", revision=store.load_library(job)["revision"])
    made = client.post(f"/api/material-jobs/{job.name}/variant", headers=headers, data=body)
    assert made.status_code == 200, made.text
    added = made.json["library"]["candidates"]["3"]
    assert len(added) == 1 and added[0]["route"] == "illustration" and added[0]["label"] == "追加の候補" and added[0]["parent_id"] is None
    # 候補がある場面では、今までどおり元の候補が要る
    refused = client.post(f"/api/material-jobs/{job.name}/variant", headers=headers,
                          data={**body, "request_id": "first-image-0000002", "revision": store.load_library(job)["revision"]})
    assert refused.status_code == 409


def test_edits_can_restart_from_the_first_version(painter):
    client, headers, root, calls, errors = painter
    job, _, original = make_job(root)
    first = post(client, headers, job, original, "colour-edit-000001", "edit", instruction="矢印を消す").json["library"]["candidates"]["1"][-1]
    second = post(client, headers, job, first, "colour-edit-000002", "edit", instruction="男性を会社員にする").json["library"]["candidates"]["1"][-1]
    assert [c.get("edit_steps") for c in latest(client, job)["library"]["candidates"]["1"]] == [None, 1, 2]
    errors.append("timeout (> 200s)")
    assert post(client, headers, job, second, "colour-edit-000003", "edit", instruction="空を青く", edit_base="first").status_code == 409
    saved = latest(client, job)["failures"]["1"]  # 頼み直す時は、選んでいた候補から開く
    assert saved["candidate_id"] == second["id"] and saved["edit_base"] == "first" and saved["instruction"] == "空を青く"
    merged = post(client, headers, job, second, "colour-edit-000004", "edit", instruction="空を青く", edit_base="first")
    assert merged.status_code == 200, merged.text
    sent = calls[-1]
    assert store.digest(sent["edit_image_path"]) == original["sha256"]
    text = sent["prompts"][0]["edit_instruction"]
    assert [text.index(step) for step in ("矢印を消す", "男性を会社員にする", "空を青く")] == sorted(
        text.index(step) for step in ("矢印を消す", "男性を会社員にする", "空を青く"))
    newest = merged.json["library"]["candidates"]["1"][-1]
    assert newest["parent_id"] == original["id"] and newest["edit_steps"] == 3
    # さらに直しても、指示は3件＋1件のまま（まとめた文が入れ子にならない）
    lib = store.load_library(job)
    assert store.edit_steps(lib, 1, lib["candidates"]["1"][-1])[1] == ["矢印を消す", "男性を会社員にする", "空を青く"]
    assert post(client, headers, job, original, "colour-edit-000005", "edit", instruction="x", edit_base="first").status_code == 409


def test_edits_after_a_flip_cannot_restart(painter):
    client, headers, root, _, _ = painter
    job, _, original = make_job(root)
    first = post(client, headers, job, original, "flip-image-0000001", "edit", instruction="人を減らす").json["library"]["candidates"]["1"][-1]
    flipped = post(client, headers, job, first, "flip-image-0000002", "flip").json["library"]["candidates"]["1"][-1]
    edited = post(client, headers, job, flipped, "flip-image-0000003", "edit", instruction="色を濃く").json["library"]["candidates"]["1"][-1]
    assert flipped["parent_id"] == first["id"] and edited["parent_id"] == flipped["id"]
    steps = {c["id"]: c.get("edit_steps") for c in latest(client, job)["library"]["candidates"]["1"]}
    assert steps == {original["id"]: None, first["id"]: 1, flipped["id"]: None, edited["id"]: None}


def test_outlined_edits_work_outside_the_economy_channel(painter):
    client, headers, root, calls, _ = painter
    job, _, original = make_job(root, channel="russia")
    outline = json.dumps([[[100, 100], [600, 100], [600, 700], [100, 700]]])
    page = client.get(f"/materials/jobs/{job.name}").text
    assert 'id="region-overlay"' in page and 'id="edit-person"' not in page and "material_regions.js" in page
    made = post(client, headers, job, original, "outline-edit-00001", "edit", instruction="消す", edit_scope="regions", regions=outline)
    assert made.status_code == 200, made.text
    assert calls[-1]["region_edit"] and made.json["library"]["candidates"]["1"][-1]["label"] == "部分修正案"
    assert post(client, headers, job, original, "outline-edit-00002", "edit", instruction="消す", edit_person="ordinary").status_code == 409


def test_outlined_edits_stay_off_for_the_original_character_style(painter):
    """すあし社長の画風は、原画の絵を決まった場所に置く作りなので、囲んだ部分だけの描き直しは使わない。"""
    client, headers, root, calls, _ = painter
    job, _, original = make_job(root, channel="otona")
    context = store.read(job / "material_context.json")
    context["profile"]["worldview_desc"] = "[OTONA_SUASI_B_V1]"
    store.save(job / "material_context.json", context)
    outline = json.dumps([[[100, 100], [600, 100], [600, 700], [100, 700]]])
    assert 'id="region-overlay"' not in client.get(f"/materials/jobs/{job.name}").text
    refused = post(client, headers, job, original, "outline-suasi-0001", "edit", instruction="消す", edit_scope="regions", regions=outline)
    assert refused.status_code == 409 and not calls


def test_the_studio_keeps_answering_while_a_zip_is_written(painter, monkeypatch):
    client, headers, root, _, _ = painter
    job, _, original = make_job(root)
    choose(job, original)
    plan = client.get(f"/api/material-jobs/{job.name}/handoff").json
    seen, real = [], material_routes._add_image

    def slow(*args):
        def other_person():
            with store.LOCK:
                seen.append(True)
        worker = threading.Thread(target=other_person)
        worker.start()
        worker.join(3)
        assert not worker.is_alive(), "書き出しの間も、ほかの人の保存が通る"
        return real(*args)

    monkeypatch.setattr(material_routes, "_add_image", slow)
    answer = client.post(f"/api/material-jobs/{job.name}/export", headers=headers,
                         json={"revision": plan["material_revision"], "selection_hash": plan["selection_hash"]})
    assert answer.status_code == 200 and seen
    with zipfile.ZipFile(io.BytesIO(answer.data)) as archive:
        assert archive.read("images/1.png") == (job / original["filename"]).read_bytes()
    assert not latest(client, job)["export"]["changed"]


def test_an_adopted_edit_is_not_reported_as_a_change_after_the_export(painter):
    """直した絵を採用した回でも、書き出した直後は「変更があります」にしない（12/26 本番で見つけた）。"""
    client, headers, root, _, _ = painter
    job, _, original = make_job(root)
    edited = post(client, headers, job, original, "snow-edit-00000001", "edit", instruction="屋根に雪を積もらせる").json["library"]["candidates"]["1"][-1]
    choose(job, edited)
    plan = client.get(f"/api/material-jobs/{job.name}/handoff").json
    answer = client.post(f"/api/material-jobs/{job.name}/export", headers=headers,
                         json={"revision": plan["material_revision"], "selection_hash": plan["selection_hash"]})
    assert answer.status_code == 200
    view = latest(client, job)
    assert view["library"]["candidates"]["1"][-1]["edit_steps"] == 1  # 画面用の数は、今までどおり出す
    assert view["export"]["last"] and not view["export"]["changed"]
    choose(job, original)
    assert latest(client, job)["export"]["changed"]


def test_a_changed_picture_is_found_while_writing(painter):
    client, headers, root, _, _ = painter
    job, _, original = make_job(root)
    choose(job, original)
    plan = client.get(f"/api/material-jobs/{job.name}/handoff").json
    (job / original["filename"]).write_bytes(b"broken")
    answer = client.post(f"/api/material-jobs/{job.name}/export", headers=headers,
                         json={"revision": plan["material_revision"], "selection_hash": plan["selection_hash"]})
    assert answer.status_code == 409 and "内容が変わっています" in answer.json["error"]
    assert not (job / "material_last_export.json").exists()


def test_reading_the_candidates_again_does_not_reread_the_files(painter, monkeypatch):
    client, headers, root, _, _ = painter
    job, _, _ = make_job(root)
    sync = lambda: client.post(f"/api/material-jobs/{job.name}/sync", headers=headers)
    assert sync().status_code == 200
    monkeypatch.setattr(store, "digest", lambda path: pytest.fail(f"読み直した: {path}"))
    assert sync().status_code == 200
    monkeypatch.undo()


def test_short_saves_pass_while_waiting_and_stop_when_sealed(guard):  # noqa: F811
    guard.jobs_busy.return_value = True
    assert not guard.drain(SHA)["ready"]
    saves = ["selection", "edit-note", "sync", "export", "review.xlsx", "comments", "comments/ab12/reply", "citations/insert", "citations/edit"]
    for name in saves:
        assert request(guard, path="/api/material-jobs/job/" + name)[0] == "200 OK", name
    assert request(guard, path="/api/jobs/job/cancel")[0] == "200 OK"
    for path in ("/start", "/api/resume/job", "/api/material-jobs/job/resume", "/api/regenerate/job/3", "/api/scene-fix",
                 "/api/material-jobs/job/citations/load", "/api/material-jobs/job/variant"):
        assert request(guard, path=path)[0] == "503 Service Unavailable", path
    guard.generating = lambda: True  # ほかの人の一括生成が続いている間だけ、1枚の候補づくりも受ける
    assert request(guard, path="/api/material-jobs/job/variant")[0] == "200 OK"
    assert request(guard, path="/start")[0] == "503 Service Unavailable"
    guard.jobs_busy.return_value = False
    assert guard.drain(SHA)["ready"]
    for name in saves + ["variant"]:
        status, body = request(guard, path="/api/material-jobs/job/" + name)
        assert status == "503 Service Unavailable" and "入れ替えています" in json.loads(body)["error"]


def test_a_running_save_still_delays_the_replacement(guard):  # noqa: F811
    guard.jobs_busy.return_value = True
    guard.drain(SHA)
    guard.jobs_busy.return_value = False
    entered, release = threading.Event(), threading.Event()

    def app(env, start):
        entered.set()
        assert release.wait(5)
        start("200 OK", [])
        return [b"ok"]
    guard.application = app
    worker = threading.Thread(target=lambda: request(guard, path="/api/material-jobs/job/selection"))
    worker.start()
    assert entered.wait(5) and not guard.drain(SHA)["ready"]
    release.set()
    worker.join(5)
    assert guard.drain(SHA)["ready"]


def test_photo_colours_are_kept_when_the_profile_is_removed(tmp_path):
    """色の範囲が違う写真でも、画面で見えている色のまま加工へ渡す。"""
    source, plain = tmp_path / "phone.png", tmp_path / "plain.png"
    lab = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
    with Image.new("RGB", (64, 36), (200, 40, 40)) as image:
        image.save(source, icc_profile=lab.tobytes())
        image.save(plain)
    for path in (source, plain):
        with Image.open(material_photo.edit_copy(path, tmp_path, "copy-" + path.stem)) as copy:
            assert all(abs(a - b) <= 3 for a, b in zip(copy.convert("RGB").getpixel((30, 18)), (200, 40, 40)))
            assert "icc_profile" not in copy.info
