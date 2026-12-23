"""始める前に断る・押し直しで二重に作らない・消す前に確かめる・ほかの案の修正を消さない（2026-12-23 [studio-brushup-20261223]）。"""
import io
import json
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import generator  # noqa: E402
import image_errors  # noqa: E402
import limb_qa  # noqa: E402
import material_comments  # noqa: E402
import material_routes  # noqa: E402
import material_store as store  # noqa: E402
import pipeline as plmod  # noqa: E402
import utils  # noqa: E402
from image_files import STORAGE_FULL  # noqa: E402
from test_material_vault import JOB, setup, submit  # noqa: E402,F401
from test_materials import choose, make_job, studio  # noqa: E402,F401
from test_stop_and_resume import Studio  # noqa: E402

SCRIPT = "日本の食料品の値段は、この5年で大きく変わりました。\n" * 12
FULL = {"level": "full", "message": "空きがありません"}


# ===== 保存先の空き =====

def test_version_tells_how_much_room_is_left_without_naming_any_work():
    space = appmod.app.test_client().get("/version").get_json()["image_storage"]
    assert set(space) == {"free_bytes", "total_bytes", "stops_below_bytes"}
    assert 0 < space["free_bytes"] <= space["total_bytes"]
    assert space["stops_below_bytes"] == store.MIN_VARIANT_FREE


def test_version_still_answers_when_the_disk_cannot_be_read(monkeypatch):
    def broken(_root):
        raise OSError("no such device")
    monkeypatch.setattr(store.shutil, "disk_usage", broken)
    answer = appmod.app.test_client().get("/version")
    assert answer.status_code == 200 and answer.get_json()["image_storage"] is None


# ===== 原稿ファイルの文字 =====

@pytest.mark.parametrize("name", ["utf-8", "utf-8-sig", "cp932", "utf-16"])
def test_manuscript_files_keep_every_character(name):
    assert utils.decode_text(SCRIPT.encode(name)) == SCRIPT


def test_a_slightly_broken_utf8_file_still_opens_and_other_bytes_are_refused():
    raw = (SCRIPT * 10).encode("utf-8")
    assert utils.decode_text(raw + b"\xe3") == SCRIPT * 10  # 最後の1文字だけ欠けた
    assert utils.decode_text(bytes(range(128, 256)) * 20) is None
    assert utils.decode_text(b"PK\x03\x04" + b"\x00\x82\xa0A" * 300) is None  # 文書や画像が、たまたま文字として読めた


# ===== 開始 =====

@pytest.fixture
def start(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "APP_PASSWORD", "")
    monkeypatch.setattr(appmod, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "output")
    (tmp_path / "output").mkdir()
    monkeypatch.setattr(appmod, "_jobs", {})
    appmod._STARTED.clear()
    monkeypatch.setattr(appmod, "resolve_channel_keys", lambda c: {"gemini": "stub", "openai": "stub", "anthropic": ""})
    started = []
    monkeypatch.setattr(appmod, "_run_pipeline_thread", lambda job, *a, **k: started.append(job))
    client = appmod.app.test_client()

    def post(**extra):
        return client.post("/start", data={"channel_id": "default", "manuscript_text": SCRIPT, **extra})
    post.client, post.started, post.root = client, started, tmp_path / "output"
    yield post
    appmod._STARTED.clear()


def test_an_old_windows_text_file_is_read_in_full(start):
    r = start.client.post("/start", data={"channel_id": "default", "manuscript_file": (io.BytesIO(SCRIPT.encode("cp932")), "原稿.txt")})
    assert r.status_code == 200
    assert (start.root / r.get_json()["job_id"] / "manuscript.txt").read_text(encoding="utf-8").strip() == SCRIPT.strip()
    r = start.client.post("/start", data={"channel_id": "default", "manuscript_file": (io.BytesIO(bytes(range(128, 256)) * 20), "x.txt")})
    assert r.status_code == 400 and "UTF-8" in r.get_json()["error"]


def test_the_recent_list_names_every_state_in_japanese(start):
    """順番待ちの回に、記録の中の言葉（queued）がそのまま出ていた。"""
    states = {"queued": "順番待ち", "running": "生成中", "error": "エラー", "interrupted": "中断", "cancelled": "停止済み"}
    for number, status in enumerate(states):
        folder = start.root / f"2026122{number}_000000_aaa{number}"
        folder.mkdir()
        store.save(folder / "job.json", {"status": status, "title": f"題{number}", "channel_id": "keizai"})
    import re
    page = start.client.get("/?legacy=1").get_data(as_text=True)
    shown = re.findall(r'flex-shrink-0 text-xs px-1\.5 py-0\.5 rounded[^>]*>\s*([^<]*?)\s*</span>', page)
    assert shown == list(states.values())[::-1]


def test_pressing_start_again_opens_the_same_job(start):
    first = start(start_key="key-1").get_json()
    again = start(start_key="key-1").get_json()
    assert again["job_id"] == first["job_id"] and again["redirect"] == first["redirect"]
    appmod._STARTED.clear()  # 再起動した後も、記録から見つける
    assert start(start_key="key-1").get_json()["job_id"] == first["job_id"]
    other = start(start_key="key-2").get_json()
    assert other["job_id"] != first["job_id"] and len(list(start.root.iterdir())) == 2
    assert start().status_code == 200 and len(list(start.root.iterdir())) == 3  # 番号の無い古い画面は今までどおり


def test_two_presses_at_once_make_one_job_and_a_refusal_can_be_retried(start, monkeypatch):
    inside, answers = threading.Event(), []
    real = appmod._start_job

    def slow(key):
        inside.set()
        time.sleep(0.2)
        return real(key)
    monkeypatch.setattr(appmod, "_start_job", slow)
    first = threading.Thread(target=lambda: answers.append(start(start_key="key-3").status_code))
    first.start()
    inside.wait(5)
    refused = start(start_key="key-3")
    first.join()
    assert refused.status_code == 409 and answers == [200] and len(list(start.root.iterdir())) == 1
    monkeypatch.setattr(appmod, "_start_job", real)
    assert start(start_key="key-4", manuscript_text="短い").status_code == 400
    assert start(start_key="key-4").status_code == 200  # 断られた番号は、直して使える


def test_nothing_is_started_when_the_disk_is_full(start, monkeypatch):
    monkeypatch.setattr(store, "storage_status", lambda root: FULL)
    r = start(start_key="key-5")
    assert r.status_code == 507 and "空き容量" in r.get_json()["error"]
    assert not list(start.root.iterdir()) and not start.started
    stopped = start.root / "20261223_000000_aaaaaa"
    stopped.mkdir()
    store.save(stopped / "job.json", {"status": "interrupted"})
    (stopped / "manuscript.txt").write_text(SCRIPT, encoding="utf-8")
    r = start.client.post(f"/api/resume/{stopped.name}")
    assert r.status_code == 507 and "空き容量" in r.get_json()["error"]
    assert store.read(stopped / "job.json")["status"] == "interrupted"
    r = start.client.post(f"/api/regenerate/{stopped.name}/1")
    assert r.status_code == 507
    assert start.client.post("/api/scene-fix", data={"sentence": "価格の話です。"}).status_code == 507


# ===== 描いている途中で空きが無くなった =====

def test_no_image_is_requested_once_the_disk_is_full(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "storage_status", lambda root: FULL)
    monkeypatch.setattr(generator, "_sync_generate_image_openai", lambda *a, **k: pytest.fail("画像の料金がかかる呼び出し"))
    seen = []
    results = generator.run_parallel_generation(
        [{"index": n, "prompt": "p", "type": "diagram"} for n in (1, 2, 3)], tmp_path / "job" / "images",
        provider="gpt-image", openai_api_key="stub", progress_callback=seen.append)
    assert [r["error"] for r in results] == [STORAGE_FULL] * 3 and {e["status"] for e in seen} == {"failed"}


def test_the_run_stops_and_can_be_resumed_when_the_disk_fills_up(tmp_path, monkeypatch):
    s = Studio(tmp_path, monkeypatch)
    normal = s.generate

    def generate(**kw):
        out = []
        for p in kw["prompts"]:
            if p["index"] == 1:
                out += normal(**{**kw, "prompts": [p]})
            else:
                kw["progress_callback"]({"index": p["index"], "status": "failed", "error": STORAGE_FULL})
                out.append({"index": p["index"], "filename": None, "success": False, "error": STORAGE_FULL})
        return out
    monkeypatch.setattr(plmod, "run_parallel_generation", generate)
    with pytest.raises(RuntimeError) as stopped:
        s.run()
    assert "残りの生成を再開" in image_errors.run_message(stopped.value)
    assert not (s.dir / "manifest.json").exists()
    monkeypatch.setattr(plmod, "run_parallel_generation", normal)
    s.run(resume=True)
    assert "draw1" not in s.calls and {r["status"] for r in s.rows().values()} == {"ok"}


def test_pictures_drawn_instead_of_photos_get_the_limb_check(tmp_path, monkeypatch):
    s, seen = Studio(tmp_path, monkeypatch), []
    monkeypatch.setattr(limb_qa, "check_limbs", lambda path, *a, **k: seen.append(int(Path(path).stem)) or {"ok": True})
    s.run(limb_check=True, allow_ai_realphoto=False)
    assert 1 in seen and seen.count(5) == 1  # 5 は写真が見つからず、AI がイラストで描いた絵


# ===== 1場面を手直し =====

@pytest.fixture
def fix(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(appmod, "APP_PASSWORD", "")
    monkeypatch.setattr(appmod, "get_channel", lambda c: {"id": "roshia", "defaults": {"type_providers": {"diagram": "gpt-image"}}})
    monkeypatch.setattr(appmod, "resolve_channel_keys", lambda c: {"gemini": "g", "openai": "o", "anthropic": ""})
    hooks = {}

    def draw(prompts, output_dir, **kw):
        out = []
        for p in prompts:
            if hook := hooks.pop(str(p["index"]), None):
                hook()
            name = f"{p['index']}.png"
            Image.new("RGB", (32, 18), "white").save(Path(output_dir) / name)
            out.append({"index": p["index"], "success": True, "filename": name})
        return out
    monkeypatch.setattr(generator, "run_parallel_generation", draw)
    client = appmod.app.test_client()
    job = client.post("/api/scene-fix", data={"channel_id": "roshia", "variant_count": "2", "sentence": "価格の話です。",
                                              "extra_instruction": "文字少なめ"}).get_json()["job_id"]
    return client, job, hooks


def test_revising_two_plans_at_once_keeps_both(fix):
    client, job, hooks = fix

    def revise(index, text):
        r = client.post(f"/api/scene-fix/{job}/revise", data={"index": index, "instruction": text})
        assert r.status_code == 200
        return r.get_json()["revision"]["filename"]

    def meanwhile():  # 案1を描いている間に、案2の修正と採用が終わる
        assert revise("2", "案2を直す") == "2_rev1.png"
        assert client.post(f"/api/scene-fix/{job}/select", data={"index": "2"}).status_code == 200
    hooks["1_rev1"] = meanwhile
    assert revise("1", "案1を直す") == "1_rev1.png"
    saved = client.get(f"/api/scene-fix/{job}").get_json()
    assert [v["filename"] for v in saved["variants"]] == ["1_rev1.png", "2_rev1.png"]
    assert saved["selected_variant"]["selected_index"] == 2 and saved["sentence"] == "価格の話です。"
    assert revise("1", "もう一度") == "1_rev2.png"
    manifest = store.read(appmod.OUTPUT_DIR / job / "manifest.json")
    assert [(r["index"], r["instruction"]) for r in manifest["revisions"]] == [
        ("2_rev1", "案2を直す"), ("1_rev1", "案1を直す"), ("1_rev2", "もう一度")]


def test_only_a_saved_scene_fix_can_be_reopened(fix):
    client, job, hooks = fix
    assert client.get("/api/scene-fix/unknown").status_code == 404
    page = client.get("/scene-fix").get_data(as_text=True)
    assert "続きを開く" in page and "showPlans(data)" in page


# ===== 回の削除 =====

def test_deleting_a_job_with_choices_needs_a_second_confirmation(studio):  # noqa: F811
    client, headers, root = studio
    d, _, image = make_job(root, name="20261223_010000_bbbbbb")
    empty, _, _ = make_job(root, name="20261223_010001_cccccc")
    choose(d, image)
    lib = store.load_library(d)
    lib["edit_notes"][image["id"]] = "ゆっくり拡大"
    store.commit_library(d, lib, "note")
    r = client.delete(f"/api/jobs/{d.name}")
    assert r.status_code == 409 and r.get_json()["needs_confirm"]
    assert "採用した場面 1 件・編集への指示 1 件" in r.get_json()["error"] and d.exists()
    material_routes.ACTIVE[(d.name, "1")] = "op"
    try:
        r = client.delete(f"/api/jobs/{d.name}?confirm=work")
        assert r.status_code == 409 and "needs_confirm" not in r.get_json() and d.exists()
    finally:
        material_routes.ACTIVE.clear()
    assert client.delete(f"/api/jobs/{d.name}?confirm=work").status_code == 200 and not d.exists()
    assert client.delete(f"/api/jobs/{empty.name}").status_code == 200  # 作業が無ければ、今までどおり1回


# ===== 読めない絵・変わった絵 =====

def test_one_unreadable_picture_does_not_block_the_others(studio):  # noqa: F811
    client, headers, root = studio
    d, _, _ = make_job(root)
    rows = store.source_rows(d)
    rows[1].update(display="image", filename="two.png")
    rows[2].update(display="image", filename="three.png")
    store.save(d / "rows_progress.json", {"rows": rows})
    (d / "images" / "two.png").write_bytes(b"broken")
    Image.new("RGB", (32, 18), "green").save(d / "images" / "three.png")
    data = client.post("/api/material-jobs/sample/sync", headers=headers).get_json()
    assert data["unreadable"] == ["2"] and set(data["library"]["candidates"]) == {"1", "3"}
    store.save(d / "job.json", {"status": "running", "channel_id": "keizai"})
    assert client.post("/api/material-jobs/sample/sync", headers=headers).get_json()["unreadable"] == []


def test_a_changed_picture_is_named_by_scene(studio, tmp_path):  # noqa: F811
    client, headers, root = studio
    d, _, image = make_job(root)
    choose(d, image)
    data = store.handoff(d)
    (d / image["filename"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="場面 1 の採用素材"):
        store.handoff(d)
    with pytest.raises(ValueError, match="場面 1 の採用素材"):
        material_routes.write_export(d, data, tmp_path / "x.zip", True, memos={})


# ===== 写真の候補・縮小版 =====

def test_photo_candidates_come_back_within_the_limit(start, monkeypatch):
    import web_searcher
    job = start.root / "20261223_020000_dddddd"
    job.mkdir()
    store.save(job / "rows_progress.json", {"rows": [{"no": 1, "web_candidates": [
        {"url": "https://example.org/fast"}, {"url": "https://example.org/slow"}]}]})
    release = threading.Event()
    monkeypatch.setattr(web_searcher, "_page_main_image", lambda url: (release.wait(10) if "slow" in url else None) or url + ".jpg")
    monkeypatch.setattr(appmod, "_CANDIDATE_SECONDS", 0.3)
    began = time.monotonic()
    items = start.client.get(f"/api/web_candidates/{job.name}/1").get_json()["items"]
    release.set()
    assert time.monotonic() - began < 5 and [i["page_url"] for i in items] == ["https://example.org/fast"]


# ===== まだ送れない控え =====

def test_only_the_newest_unsent_backup_is_kept(setup):  # noqa: F811
    client, headers, v, gate, d, old, objects, sign = setup
    first, _ = submit(setup, True)
    v.sending = first.name  # 送っている途中
    assert client.get(f"/materials/jobs/{JOB}/download").status_code == 200
    second, = [f for f in v.pending.iterdir() if f != first]
    v.sending = ""
    (second / "oid").write_bytes(b'"sent"')  # 送り終えて、照合を待っている
    assert client.get(f"/materials/jobs/{JOB}/download").status_code == 200
    left = {f.name for f in v.pending.iterdir()}
    assert second.name in left and first.name not in left and len(left) == 2
    (second / "oid").unlink()
    assert client.get(f"/materials/jobs/{JOB}/download").status_code == 200
    newest, = list(v.pending.iterdir())
    v.transfer(gate, first)  # 置き換わった控えは、何もせずに戻る
    v.transfer(gate, newest)
    assert not list(v.pending.iterdir()) and len(list(v.ready.glob("*/*.json"))) == 1


def test_many_scene_fixes_do_not_hide_the_started_job(start):
    first = start(start_key="key-9").get_json()["job_id"]
    for n in range(25):
        (start.root / f"scene_fix_20261223_0000{n:02d}_abcdef").mkdir()
    appmod._STARTED.clear()  # 再起動した後
    assert start(start_key="key-9").get_json()["job_id"] == first


def test_a_broken_plan_does_not_hide_the_other_plan(studio):  # noqa: F811
    client, headers, root = studio
    folder, _, _ = make_job(root)
    Image.new("RGB", (32, 18), "red").save(folder / "images" / "a.png")
    (folder / "images" / "b.png").write_bytes(b"broken")
    rows = store.read(folder / "rows_progress.json")
    rows["rows"].append({"no": 9, "sentence": "二つの案です。", "display": "image", "filename": "a.png", "diagram_variants": [
        {"filename": "b.png", "label": "図解", "route": "diagram"}, {"filename": "a.png", "label": "イラスト", "route": "illustration"}]})
    store.save(folder / "rows_progress.json", rows)
    answer = client.post("/api/material-jobs/sample/sync", headers=headers).get_json()
    assert answer["unreadable"] == ["9"] and [c["label"] for c in answer["library"]["candidates"]["9"]] == ["イラスト・第2案"]


def test_a_transparent_png_with_few_colours_stays_transparent(tmp_path):
    import material_photo
    from PIL import ImageCms
    image = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    image.paste((200, 40, 40, 255), (0, 0, 20, 20))
    source = tmp_path / "few.png"
    image.quantize(8).save(source, icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    with Image.open(source) as saved:
        assert saved.mode == "P" and "transparency" in saved.info and saved.info.get("icc_profile")
    with Image.open(material_photo.edit_copy(source, tmp_path, "copy")) as copy:
        assert copy.mode == "RGBA" and copy.getpixel((35, 10))[3] == 0 and copy.getpixel((5, 10))[3] == 255
