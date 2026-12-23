"""止まった回の続き・後始末・写真探しが、人の直しと記録を壊さない（2026-12-24 [studio-brushup-20261223]）。"""
import errno
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import commons_searcher  # noqa: E402
import deploy_guard  # noqa: E402
import generator  # noqa: E402
import job_control  # noqa: E402
import job_recovery  # noqa: E402
import limb_qa  # noqa: E402
import material_citations  # noqa: E402
import material_store as store  # noqa: E402
import pipeline as plmod  # noqa: E402
import prompter  # noqa: E402
import web_searcher  # noqa: E402
from row_generation import NO_PHOTO, by_hand, shows_photo  # noqa: E402
from test_keep_going_20261223 import _follow_up, _job, _press, isolated  # noqa: E402,F401
from test_stop_and_resume import Studio  # noqa: E402

ONE, TWO = "20261223_100000_aaa001", "20261223_110000_bbb002"


def _client(csrf=False):
    client = appmod.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        if csrf:
            session["material_csrf"] = "t"
    return client


def _busy():
    return deploy_guard.jobs_busy_for(appmod)


def _state(folder):
    return json.loads((folder / "job.json").read_text(encoding="utf-8"))


def _disk_full(monkeypatch, name):
    """name の保存だけが、空き不足で失敗する。"""
    real = store.save

    def save(path, *a, **k):
        if Path(path).name == name:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, *a, **k)
    monkeypatch.setattr(store, "save", save)


# ===== 再起動した後の後始末 =====

def test_a_job_deleted_while_waiting_does_not_come_back(isolated, monkeypatch):  # noqa: F811
    """後始末が前の回を待つ間に消した回は、番号だけの記録が作り直され、更新と受付が止まったままになっていた。"""
    _job(isolated, ONE, minutes=9)
    two = _job(isolated, TWO, minutes=2)
    deploy_guard.interrupt_orphaned_jobs(isolated)
    appmod._REDRAWING[ONE] += 1  # 1つ目の回は、1枚を直している人がいる → 後始末は終わるまで待つ
    steps = []

    def sleep(seconds):
        steps.append(seconds)
        if seconds == 5 and steps.count(5) == 1:
            assert _client().delete(f"/api/jobs/{TWO}").status_code == 200
            with appmod._RESUME_LOCK:
                del appmod._REDRAWING[ONE]
        else:
            time.sleep(0.01)
    monkeypatch.setattr(appmod, "_run_pipeline_body", lambda job, *a, **k: appmod._set_job_state(job, status="completed"))
    monkeypatch.setattr(appmod, "_post_notice", lambda *a: True)
    import restart_followup
    restart_followup.follow_up(appmod, sleep=sleep)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (appmod._QUEUE or appmod._RUNNING["job_id"]):
        time.sleep(0.02)
    assert not two.exists() and TWO not in appmod._jobs and not _busy()
    guard = deploy_guard.DeployGuard(appmod.app, isolated.parent, "test-only", "b" * 40, "one", _busy)
    assert guard.drain("a" * 40)["ready"]  # 更新を待たせない


def test_a_late_record_does_not_bring_back_a_deleted_job(isolated):  # noqa: F811
    appmod._set_job_state(ONE, status="completed")
    appmod._add_log(ONE, "system", "消した後に届いた知らせ")
    assert not (isolated / ONE).exists()


def test_a_job_that_had_finished_is_shown_as_finished_after_a_restart(isolated, monkeypatch):  # noqa: F811
    """完成の記録を書いた直後に落ちた回を、もう一度作り始めない。"""
    folder = _job(isolated, ONE)
    store.save(folder / "manifest.json", {"title": "題", "rows": [], "generated": 3, "failed": 0, "total_sentences": 5,
                                          "completed_at": "2026-12-24T00:00:00"})
    deploy_guard.interrupt_orphaned_jobs(isolated)
    assert _state(folder)["status"] == "completed"
    started, sent, done = _follow_up(monkeypatch)
    assert not started and not sent
    # 前に作り終えて、足りない分を作り直している途中だった回は、終わったことにしない（印の無い記録）
    other = _job(isolated, TWO)
    store.save(other / "manifest.json", {"title": "題", "rows": []})
    deploy_guard.interrupt_orphaned_jobs(isolated)
    assert _state(other)["status"] == "interrupted"


def test_a_job_restarted_by_a_person_is_left_to_that_person(isolated, monkeypatch):  # noqa: F811
    """後始末が前の回を待つ間に、人が再開した回。動いている記録を「中断」に書き戻さない。"""
    _job(isolated, ONE, minutes=9)
    two = _job(isolated, TWO, minutes=2)
    deploy_guard.interrupt_orphaned_jobs(isolated)
    appmod._REDRAWING[ONE] += 1
    working, finish, once = threading.Event(), threading.Event(), []

    def body(job, *a, **k):
        appmod._set_job_state(job, status="running", message="図解の指示文を作っています")
        if job == TWO:
            working.set()
            assert finish.wait(20)
        appmod._set_job_state(job, status="completed")
    monkeypatch.setattr(appmod, "_run_pipeline_body", body)
    monkeypatch.setattr(appmod, "_post_notice", lambda *a: True)

    def sleep(seconds):
        if seconds == 5 and not once:
            once.append(1)
            assert _press(f"/api/resume/{TWO}").status_code == 200 and working.wait(5)
            with appmod._RESUME_LOCK:
                del appmod._REDRAWING[ONE]
        time.sleep(0.01)
    import restart_followup
    done = dict(restart_followup.follow_up(appmod, sleep=sleep))
    assert done.get(TWO) in (None, "running") and _state(two)["status"] == "running" and _busy()
    finish.set()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (appmod._QUEUE or appmod._RUNNING["job_id"]):
        time.sleep(0.02)
    assert _state(two)["status"] == "completed"


def test_deleting_and_restarting_do_not_overlap(isolated, monkeypatch):  # noqa: F811
    """消している途中の回を自動の再開が拾い、消えた回のために有料の画像を頼んでいた。"""
    folder = _job(isolated, ONE, "interrupted")
    drawn, answers, real = [], [], appmod.shutil.rmtree
    monkeypatch.setattr(appmod, "_run_pipeline_body", lambda job, *a, **k: drawn.append(job))

    def slow(path, *a, **k):
        thread = threading.Thread(target=lambda: answers.append(appmod._resume_job(ONE, "自動の再開", only={"interrupted"})))
        thread.start()
        thread.join(0.3)
        assert not answers  # 消し終わるまで待っている
        real(path, *a, **k)
        slow.thread = thread
    monkeypatch.setattr(appmod.shutil, "rmtree", slow)
    assert _client().delete(f"/api/jobs/{ONE}").status_code == 200
    slow.thread.join(10)
    time.sleep(0.2)
    assert not drawn and not folder.exists() and not _busy()


def test_rows_left_as_generating_are_settled_but_a_live_redraw_is_not(isolated):  # noqa: F811
    """落ちた回の「生成中」は片づける。いま人が直している1枚の「生成中」は、本当に動いているので触らない。"""
    rows = {"rows": [{"no": 1, "status": "generating", "display": "image", "filename": "1.png"}]}
    folder = _job(isolated, ONE, "completed", minutes=600)
    Image.new("RGB", (32, 18), "red").save(folder / "images" / "1.png")
    store.save(folder / "rows_progress.json", rows)
    appmod._REDRAWING[ONE] += 1
    try:
        job_recovery.WorkerRecovery(appmod)()
        assert store.read(folder / "rows_progress.json")["rows"][0]["status"] == "generating"
    finally:
        del appmod._REDRAWING[ONE]
    job_recovery.WorkerRecovery(appmod)()
    assert store.read(folder / "rows_progress.json")["rows"][0]["status"] != "generating"


# ===== 記録を保存できない時 =====

def test_an_end_that_could_not_be_saved_does_not_block_the_next_update(isolated, monkeypatch):  # noqa: F811
    folder = _job(isolated, ONE)
    appmod._set_job_state(ONE, status="running", channel_id="keizai")
    with monkeypatch.context() as patch:
        _disk_full(patch, "job.json")
        appmod._set_job_state(ONE, status="error", message="空きがなくて止まりました")
    assert _state(folder)["status"] == "running"  # 保存されている記録は古いまま
    assert appmod._get_job_state(ONE)["status"] == "error" and not _busy()


def test_reading_sources_leaves_no_mark_when_it_could_not_start(isolated, monkeypatch):  # noqa: F811
    """「準備中」の印だけが残ると、更新がいつまでも始まらず、もう一度も押せなかった。"""
    folder = _job(isolated, ONE, "completed")
    store.save(folder / "material_context.json", {"channel_id": "economy", "trello_url": "https://trello.com/c/abcdefgh"})
    client = _client(csrf=True)
    monkeypatch.setitem(appmod.app.config, "TESTING", False)  # ほかの試験の設定が残っていても、本番と同じ返事（500）にする
    with monkeypatch.context() as patch:
        _disk_full(patch, material_citations.FILE)
        r = client.post(f"/api/material-jobs/{ONE}/citations", json={}, headers={"X-Material-CSRF": "t"})
        assert r.status_code >= 400
    assert not material_citations._ACTIVE and not _busy()


@pytest.mark.parametrize("raw", [b'{"rows": [', '{"rows": [{"prompt": "日本'.encode("utf-8")[:-1]])
def test_an_unreadable_record_is_not_overwritten(isolated, raw):  # noqa: F811
    folder = _job(isolated, ONE, "completed")
    (folder / "prompts.json").write_bytes(raw)
    appmod._save_regen_prompt(folder, {"no": 2, "prompt": "新しい指示文"})
    assert (folder / "prompts.json").read_bytes() == raw


# ===== 人が直した1枚 =====

@pytest.fixture
def studio(tmp_path, monkeypatch):
    s = Studio(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "_jobs", {})
    monkeypatch.setattr(appmod, "_notify_job_done", lambda *a, **k: None)
    monkeypatch.setattr(appmod, "resolve_channel_keys", lambda c: {"gemini": "stub", "openai": "stub", "anthropic": ""})

    s.asked = {}

    def one(prompts, output_dir, **k):  # 人が押した「作り直す」の画像（偽物）
        no = prompts[0]["index"]
        s.asked[no] = prompts[0]["prompt"]
        Image.effect_noise((160, 90), 90).convert("RGB").save(Path(output_dir) / f"{no}.png")
        return [{"index": no, "filename": f"{no}.png", "success": True, "error": ""}]
    monkeypatch.setattr(generator, "run_parallel_generation", one)
    monkeypatch.setattr(prompter, "generate_all_prompts", lambda c, rows, **k: [{**r, "prompt": "p", "allowed_terms": []} for r in rows])
    s.monkeypatch = monkeypatch
    yield s
    job_control.clear(s.dir)


def _stop(studio, at="draw4", **options):
    with pytest.raises(job_control.JobCancelled):
        studio.run(stop_at=at, **options)
    appmod._set_job_state(studio.dir.name, status="cancelled")


def test_a_picture_fixed_by_a_person_survives_the_rest_of_the_run(studio):
    """続きを作ると、人が指示を入れて直した絵が、自動の見直しで描き直されて消えていた。"""
    _stop(studio)
    client = _client()
    assert client.post(f"/api/regenerate/{studio.dir.name}/2", data={"extra_instruction": "矢印を青に"}).status_code == 200
    # 写真の場面をイラストに替えた時は、前の写真の出典を残さない
    assert client.post(f"/api/regenerate/{studio.dir.name}/6", data={"force_route": "illustration"}).status_code == 200
    mine = {no: (studio.dir / "images" / f"{no}.png").read_bytes() for no in (2, 6)}
    assert studio.rows()[2]["hand_fixed"] and not studio.rows()[6].get("web_source_url")
    # ふつうの直しは今の絵を元に描く。写真を絵に替える時は、他人の写真を元にしない
    assert "attached existing image" in studio.asked[2] and "attached existing image" not in studio.asked[6]
    studio.bad = {2, 6}  # 自動の見直しは「要修正」と言う
    studio.run(resume=True)
    rows = studio.rows()
    assert all((studio.dir / "images" / f"{no}.png").read_bytes() == mine[no] for no in (2, 6))
    assert not {"draw2", "draw6"} & set(studio.calls)
    assert rows[2]["filename"] == "2.png" and rows[6]["filename"] == "6.png" and rows[6]["route"] == "illustration"
    assert not any(rows[6].get(key) for key in ("web_source_url", "license", "attribution", "web_local_file"))


def test_a_photo_picked_by_a_person_survives_the_rest_of_the_run(studio):
    _stop(studio)

    def download(url, path):
        Image.new("RGB", (64, 36), "purple").save(path, "JPEG")
        return True
    studio.monkeypatch.setattr(web_searcher, "download_thumbnail", download)
    for no in (6, 1):  # 写真の場面と、絵の場面
        r = _client().post(f"/api/web_pick/{studio.dir.name}/{no}", data={
            "page_url": f"https://picked.example/{no}", "image_url": f"https://picked.example/{no}.jpg", "title": "選んだ写真"})
        assert r.status_code == 200, r.get_json()
    mine = {no: (studio.dir / "images" / f"{no}.jpg").read_bytes() for no in (6, 1)}
    manifest = studio.run(resume=True)
    for no in (6, 1):
        row = studio.rows()[no]
        assert (row["filename"], row["web_source_url"], row["route"]) == (f"{no}.jpg", f"https://picked.example/{no}", "web_photo")
        assert (studio.dir / "images" / f"{no}.jpg").read_bytes() == mine[no]
    assert not {"draw1", "draw6"} & set(studio.calls) and manifest["failed"] == 0


def test_making_a_photo_scene_again_looks_for_another_photo(studio):
    """写真の場面の「再生成」は、指示文が無いという失敗になっていた。いまは写真を探し直す。"""
    studio.run()
    asked = []

    def search(client, selections, **k):
        asked.append(selections[0]["query"])
        return {6: {"thumb_url": "https://example.org/new.jpg", "source_url": "https://example.org/new", "source_title": "別の写真",
                    "license": "CC BY 4.0", "attribution": "Photo by Someone"}}
    studio.monkeypatch.setattr(commons_searcher, "run_commons_search_for_selections", search)
    studio.monkeypatch.setattr(commons_searcher, "suggest_query", lambda *a: {"query": "port", "topic": "港"})
    studio.monkeypatch.setattr(appmod, "_job_defaults", lambda *a: {"photo_source": "commons"})
    r = _client().post(f"/api/regenerate/{studio.dir.name}/6", data={"extra_instruction": "港がよく見える写真"})
    row = studio.rows()[6]
    assert r.status_code == 200, r.get_json()
    assert asked == ["port"] and not studio.asked
    assert (row["web_source_url"], row["license"], row["route"], row["status"]) == ("https://example.org/new", "CC BY 4.0", "web_photo", "ok")


def test_a_photo_found_after_the_end_does_not_change_the_finished_run(studio):
    """写真探しが時間を超え、代わりの絵で完成した後に写真が見つかると、出典だけが絵に付き、人の直しも消えていた。"""
    release, over, stopped = threading.Event(), threading.Event(), []

    def search(client, selections, item_callback=None, should_stop=None, **k):
        release.wait(30)
        stopped.append(should_stop())
        for no in (5, 6):  # 合図を見ない探し方でも、終わった回は変わらない
            item_callback({"no": no, "thumb_url": f"https://example.org/{no}.jpg", "source_url": f"https://example.org/{no}",
                           "license": "CC BY-SA 4.0", "attribution": "Photo"})
        over.set()
        return {}
    studio.monkeypatch.setattr(commons_searcher, "run_commons_search_for_selections", search)
    wait = plmod.SentencePipeline._wait_or_stop
    studio.monkeypatch.setattr(plmod.SentencePipeline, "_wait_or_stop", lambda self, f, seconds: wait(self, f, seconds / 300))
    studio.run()
    appmod._update_regen_snapshot(studio.dir, 1, True, filename="1.png", extra={"regen_note": "人が直した絵"})
    before = studio.rows()
    assert before[5]["filename"] == "5.png"
    release.set()
    assert over.wait(10)
    time.sleep(0.2)
    assert stopped == [True] and studio.rows() == before


def test_the_limb_check_is_not_repeated_on_every_restart(studio):
    """直らなかった絵を、続きを作るたびに2回ずつ描き直していた（そのたびに画像代がかかる）。"""
    inner, judged = studio.generate, []
    studio.monkeypatch.setattr(plmod, "run_parallel_generation", lambda **kw: inner(**{"progress_callback": lambda info: None, **kw}))

    def check(path, reference="", **k):
        no = int(Path(path).stem)
        judged.append(no)
        return {"ok": no != 1, "problems": ["腕が3本"] if no == 1 else []}
    studio.monkeypatch.setattr(limb_qa, "check_limbs", check)
    _stop(studio, "fallback_prompt", limb_check=True)
    assert studio.calls.count("draw1") == 1 + plmod.SentencePipeline.LIMB_FIX_ROUNDS and judged.count(1) == 3
    assert "2回作り直しても直らず" in studio.rows()[1]["verify_reason"]
    judged.clear()
    studio.run(resume=True, limb_check=True)
    assert "draw1" not in studio.calls and 1 not in judged
    assert "2回作り直しても直らず" in studio.rows()[1]["verify_reason"]  # 注意は、作り終えた後も残る


def test_the_mark_of_a_person_clears_only_what_belonged_to_the_old_picture():
    photo = {"no": 1, "route": "web_photo", "engine": "web", "filename": "1.jpg", "web_source_url": "https://example.org", "license": "CC0",
             "verify_issue": True}
    fields = by_hand(photo, "illustration", chart_spec={"v": 1})
    assert fields["hand_fixed"] and fields["chart_spec"] == {"v": 1} and not fields["verify_issue"]
    assert all(fields[key] == "" for key in NO_PHOTO)
    drawn = {"route": "diagram", "engine": "ai", "filename": "1.png", "web_source_url": "https://example.org"}  # 参考のページを添えた絵
    assert "web_source_url" not in by_hand(drawn) and shows_photo(photo) and not shows_photo(drawn) and not shows_photo(None)


def test_a_scene_that_is_not_in_the_table_is_not_added(studio):
    studio.run()
    before = (studio.dir / "rows_progress.json").read_bytes()
    appmod._update_regen_snapshot(studio.dir, 99, True, filename="99.png")
    assert (studio.dir / "rows_progress.json").read_bytes() == before
