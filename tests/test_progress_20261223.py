"""進捗画面：生成中の作り直しを断る・簡易の指示文の作り直し・軽い一覧（2026-12-23 [studio-brushup-20261223]）。"""
import json
from pathlib import Path
import sys

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as appmod  # noqa: E402
import generator  # noqa: E402
import material_routes  # noqa: E402
import prompter  # noqa: E402
import utils  # noqa: E402

JOB = "20261223_100000_abcdef"


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(appmod, "APP_PASSWORD", "test-password")
    monkeypatch.setattr(appmod, "_RUNNING", {"job_id": None})
    monkeypatch.setattr(appmod, "_QUEUE", [])
    monkeypatch.setattr(appmod, "_jobs", {})
    folder = tmp_path / "output" / JOB
    (folder / "images").mkdir(parents=True)
    (folder / "job.json").write_text(json.dumps({"channel_id": "keizai", "status": "completed", "provider": "nanobanana"}), encoding="utf-8")
    rows = [{"no": 1, "sentence": "価格が上がります。", "type": "illustration", "route": "illustration",
             "prompt": "simple prompt", "prompt_fallback": True, "allowed_terms": []},
            {"no": 2, "sentence": "数字を比べます。", "type": "illustration", "route": "illustration", "prompt": "good prompt"}]
    (folder / "prompts.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")
    (folder / "rows_progress.json").write_text(json.dumps({"rows": [
        {**r, "status": "ok", "display": "image", "filename": f"{r['no']}.png", "engine": "ai"} for r in rows]}), encoding="utf-8")
    for no in (1, 2):
        Image.effect_noise((960, 540), 60).convert("RGB").save(folder / "images" / f"{no}.png")
    client = appmod.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    client.folder = folder
    return client


def _rows(folder, name="rows_progress.json"):
    return {r["no"]: r for r in json.loads((folder / name).read_text(encoding="utf-8"))["rows"]}


@pytest.mark.parametrize("path, data", [
    (f"/api/regenerate/{JOB}/1", {"data": {}}),
    (f"/api/web_pick/{JOB}/1", {"data": {"page_url": "https://example.org/a"}}),
    (f"/api/chart_variant/{JOB}/1", {"json": {"variant": "screen"}})])
@pytest.mark.parametrize("where", ["running", "waiting"])
def test_single_redraws_wait_until_the_job_has_finished(job, monkeypatch, path, data, where):
    """生成中に1枚だけ作り直すと、生成の本体が手元の古い記録で書き戻し、絵と記録が食い違っていた。"""
    if where == "running":
        appmod._RUNNING["job_id"] = JOB
    else:
        appmod._QUEUE.append(JOB)
    monkeypatch.setattr(appmod, "_preserve_before_regen", lambda *a: pytest.fail("何も変えない"))
    before = {p.name: p.read_bytes() for p in job.folder.rglob("*") if p.is_file()}
    response = job.post(path, **data)
    assert response.status_code == 409 and "生成が終わってから" in response.get_json()["error"]
    assert {p.name: p.read_bytes() for p in job.folder.rglob("*") if p.is_file()} == before


def _draw(monkeypatch, seen):
    def generate(prompts, output_dir, **kwargs):
        seen.update(entry=prompts[0], edit=kwargs.get("edit_image_path"))
        Image.new("RGB", (32, 18), "red").save(Path(output_dir) / f"{prompts[0]['index']}.png")
        return [{"success": True, "filename": f"{prompts[0]['index']}.png"}]
    monkeypatch.setattr(generator, "run_parallel_generation", generate)
    monkeypatch.setattr(utils, "get_anthropic_client", lambda key="": object())


def test_redrawing_a_simple_prompt_asks_for_a_real_one_first(job, monkeypatch):
    seen, asked = {}, []
    _draw(monkeypatch, seen)
    monkeypatch.setattr(prompter, "generate_all_prompts", lambda client, rows, **k: asked.append([r["no"] for r in rows]) or [
        {**{k: v for k, v in rows[0].items() if k != "prompt_fallback"}, "prompt": "renewed prompt", "allowed_terms": ["価格"]}])
    assert job.post(f"/api/regenerate/{JOB}/1").get_json()["ok"]
    assert asked == [[1]] and seen["entry"]["prompt"] == "renewed prompt"
    assert seen["entry"]["allowed_terms"] == ["価格"] and seen["edit"] is None  # 簡易の指示で描いた絵は元にしない
    assert not _rows(job.folder)[1].get("prompt_fallback")
    saved = _rows(job.folder, "prompts.json")
    assert saved[1]["prompt"] == "renewed prompt" and not saved[1]["prompt_fallback"] and saved[2]["prompt"] == "good prompt"
    # 普通の指示文の場面は、今までどおり元の絵を見本に直す（指示文は頼み直さない）
    assert job.post(f"/api/regenerate/{JOB}/2").get_json()["ok"]
    assert asked == [[1]] and seen["edit"].endswith("2.png")


@pytest.mark.parametrize("answer", ["simple", "error"])
def test_redrawing_still_works_while_the_ai_is_silent(job, monkeypatch, answer):
    seen = {}
    _draw(monkeypatch, seen)

    def silent(client, rows, **k):
        if answer == "error":
            raise RuntimeError("worker_unavailable")
        return [dict(rows[0])]
    monkeypatch.setattr(prompter, "generate_all_prompts", silent)
    assert job.post(f"/api/regenerate/{JOB}/1").get_json()["ok"]
    assert "simple prompt" in seen["entry"]["prompt"] and seen["edit"].endswith("1.png")
    assert _rows(job.folder)[1]["prompt_fallback"] is True  # 印は残り、後でもう一度頼み直せる


def test_rows_are_sent_again_only_when_they_change(job):
    first = job.get(f"/api/rows/{JOB}")
    assert first.status_code == 200 and len(first.get_json()["rows"]) == 2
    tag = {"If-None-Match": first.headers["ETag"]}
    again = job.get(f"/api/rows/{JOB}", headers=tag)
    assert again.status_code == 304 and again.data == b"" and again.headers["ETag"] == first.headers["ETag"]
    appmod._update_regen_snapshot(job.folder, 2, True, filename="new.png")
    changed = job.get(f"/api/rows/{JOB}", headers=tag)
    assert changed.status_code == 200 and changed.get_json()["rows"][1]["filename"] == "new.png"
    missing = job.get("/api/rows/20261223_999999_abcdef")
    assert missing.status_code == 200 and missing.get_json() == {"rows": []}


def test_progress_list_uses_small_images(job, monkeypatch):
    original = (job.folder / "images" / "1.png").stat().st_size
    small = job.get(f"/materials/progress-image/{JOB}/1.png")
    assert small.status_code == 200 and small.mimetype == "image/webp" and len(small.data) < original / 3
    assert "private" in small.headers["Cache-Control"]
    assert {p.name for p in job.folder.iterdir()} == {"images", "job.json", "prompts.json", "rows_progress.json"}  # 保存先は増やさない
    # 縮小の処理が混んでいる時は、待たせずに原寸を返す
    material_routes._card_image.cache_clear()
    monkeypatch.setattr(material_routes._CARD_SLOTS, "acquire", lambda blocking=True: False)
    full = job.get(f"/materials/progress-image/{JOB}/1.png")
    assert full.status_code == 200 and full.mimetype == "image/png" and len(full.data) == original
    for bad in (f"/materials/progress-image/{JOB}/9.png", f"/materials/progress-image/{JOB}/..%2Fjob.json"):
        assert job.get(bad).status_code in (404, 409)
    with job.session_transaction() as session:
        session.clear()
    assert job.get(f"/materials/progress-image/{JOB}/1.png").status_code in (302, 401)


def test_a_photo_substitute_can_be_redrawn(job, monkeypatch):
    """写真の代わりに描く文は、指示文が prompts.json に無い。以前は「見つかりません」で作り直せなかった。"""
    path = job.folder / "rows_progress.json"
    rows = json.loads(path.read_text(encoding="utf-8"))["rows"]
    rows.append({"no": 3, "sentence": "港の様子です。", "type": "illustration", "route": "illustration", "engine": "ai", "web_fallback": True,
                 "status": "failed", "prompt": "simple prompt", "prompt_fallback": True, "error": "描いていません", "display": "image"})
    path.write_text(json.dumps({"rows": rows}), encoding="utf-8")
    seen = {}
    _draw(monkeypatch, seen)
    monkeypatch.setattr(prompter, "generate_all_prompts", lambda client, rows, **k: [{**rows[0], "prompt": "good port", "prompt_fallback": False}])
    r = job.post(f"/api/regenerate/{JOB}/3")
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen["entry"]["prompt"].startswith("good port") and _rows(job.folder)[3]["status"] == "ok"
    assert _rows(job.folder, "prompts.json")[3]["prompt"] == "good port"


def test_two_redraws_at_once_keep_both_prompts(job):
    import threading
    for _ in range(15):
        threads = [threading.Thread(target=appmod._save_regen_prompt, args=(job.folder, {"no": no, "prompt": f"new {no}"})) for no in (1, 2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert {no: r["prompt"] for no, r in _rows(job.folder, "prompts.json").items()} == {1: "new 1", 2: "new 2"}
        (job.folder / "prompts.json").write_text(json.dumps({"rows": [{"no": 1, "prompt": "a"}, {"no": 2, "prompt": "b"}]}), encoding="utf-8")


def test_the_progress_page_knows_that_the_rest_will_start_by_itself(job, monkeypatch):
    """再起動で止まった直後は「まもなく自動で始めます」。始まらない回では、再開を押してもらう案内のまま。"""
    from datetime import datetime
    now = datetime.now().isoformat(timespec="seconds")
    stopped = {"status": "interrupted", "recovery_reason": "worker_restarted", "recovery_last_update": now, "updated_at": now,
               "restart_followed_up": "", "auto_resumed_at": "", "cancel_requested_at": ""}

    def soon(**change):
        appmod._set_job_state(JOB, **{**stopped, **change})
        return job.get(f"/api/status/{JOB}").json.get("resuming_soon")

    assert soon() is True
    assert soon(restart_followed_up=now) is False
    assert soon(auto_resumed_at=now) is False
    assert soon(cancel_requested_at=now) is False
    assert soon(recovery_reason="") is False
    assert soon(status="running") is None
    monkeypatch.setenv("AUTO_RESUME_INTERRUPTED", "0")
    assert soon() is False
