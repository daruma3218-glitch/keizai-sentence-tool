"""AI の答えが遅い・届かない時の動きと、再起動で止まった回の後始末（2026-12-23 [studio-brushup-20261223]）。

12月の実測：大きな一括生成7回のうち3回で、時間の上限の少し後に届いた答え（分類5束・指示文6束）を捨て、
簡易の指示文で有料の画像を描いていた。12/11 は再起動で止まった回に44分気づかれなかった。
"""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as appmod  # noqa: E402
import deploy_guard  # noqa: E402
import job_control  # noqa: E402
import material_store  # noqa: E402
import pipeline as plmod  # noqa: E402
import prompter  # noqa: E402
import restart_followup  # noqa: E402
import router  # noqa: E402
from test_stop_and_resume import Studio  # noqa: E402
from utils import AIUnavailable  # noqa: E402


# ===== 時間の上限の後に届いた答え =====
def _rows(count):
    return [{"no": n, "sentence": f"{n}つ目の文です。", "type": "illustration"} for n in range(1, count + 1)]


def _route(no):
    return {"no": no, "route": "diagram", "reason": "AI の答え", "importance": 4}


def test_router_uses_answers_that_arrive_after_the_time_limit(monkeypatch):
    """上限の時に答えを待っていた2束は使い、まだ始まっていない1束だけを機械の決まりで振り分ける。"""
    def slow(client, chunk, *a):
        time.sleep(0.6)
        return [_route(r["no"]) for r in chunk]
    monkeypatch.setattr(router, "_route_chunk", slow)
    monkeypatch.setattr(router, "router_overall_timeout", lambda *a: 0.2)
    logs, stats = [], {}
    got = router.route_all_sentences(None, _rows(120), "題", max_workers=2, stats=stats,
                                     log=lambda kind, text, *a: logs.append(text))
    simple = [no for no, v in got.items() if v.get(router.FALLBACK_KEY)]
    assert simple == list(range(81, 121)) and stats == {"unanswered": 40}
    assert all(got[no]["reason"] == "AI の答え" for no in range(1, 81))
    assert sum("時間の上限の後に届いた答えを使いました" in t for t in logs) == 2
    assert any("40 文を機械の決まりで振り分けました" in t and "№81" in t for t in logs)


def test_router_counts_only_missing_answers_as_unanswered(monkeypatch):
    """AI が応答しなかった束と、答えの形が崩れた束を分けて数える（止めるのは応答が無い時だけ）。"""
    def answer(client, chunk, *a):
        if chunk[0]["no"] == 1:
            raise AIUnavailable("worker_unavailable")
        if chunk[0]["no"] == 41:
            return []  # JSON が読めなかった
        return [_route(str(r["no"])) for r in chunk] + [_route(7), {"no": 81, "route": "お絵かき"}]
    monkeypatch.setattr(router, "_route_chunk", answer)
    stats = {}
    got = router.route_all_sentences(None, _rows(120), "題", max_workers=3, stats=stats)
    assert stats == {"unanswered": 40}
    assert not got[81].get(router.FALLBACK_KEY) and got[81]["reason"] == "AI の答え"  # 数字の文字列も受け取る
    assert got[7].get(router.FALLBACK_KEY)  # 別の束の番号の答えは、その文の答えとして使わない


def test_router_time_limit_grows_with_the_number_of_rounds():
    assert router.router_overall_timeout(1, 2) == 2 * 150 + 60
    assert router.router_overall_timeout(7, 2) == 4 * 120 + 60  # 241文の回（以前は 240秒で打ち切っていた）
    assert router.router_overall_timeout(7, 4) == 2 * 150 + 60


def test_prompter_uses_answers_that_arrive_after_the_time_limit(monkeypatch):
    def slow(client, batch, *a):
        time.sleep(0.6)
        return [{"no": r["no"], "prompt": "good prompt", "type": "illustration", "allowed_terms": []} for r in batch]
    monkeypatch.setattr(prompter, "generate_prompts_batch", slow)
    monkeypatch.setattr(prompter, "prompter_overall_timeout", lambda *a: 0.2)
    stats = {}
    got = prompter.generate_all_prompts(None, _rows(24), title="題", max_workers=2, stats=stats)
    assert [r["no"] for r in got if r.get(prompter.FALLBACK_KEY)] == list(range(17, 25))
    assert all(r["prompt"] == "good prompt" for r in got[:16]) and stats == {"unanswered": 8, "silent": list(range(17, 25))}


def test_a_repeated_prompt_request_clears_the_old_mark(monkeypatch):
    monkeypatch.setattr(prompter, "generate_prompts_batch", lambda client, batch, *a: [
        {"no": r["no"], "prompt": "good prompt", "type": "illustration"} for r in batch])
    row = {**_rows(1)[0], prompter.FALLBACK_KEY: True}
    assert prompter.FALLBACK_KEY not in prompter.generate_all_prompts(None, [row], title="題")[0]


# ===== AI がほとんど答えない時は、有料の画像を作る前に止める =====
@pytest.fixture
def studio(tmp_path, monkeypatch):
    s = Studio(tmp_path, monkeypatch)
    yield s
    job_control.clear(s.dir)


def test_it_stops_before_paid_images_when_the_router_gets_no_answers(studio, monkeypatch):
    normal = plmod.route_all_sentences

    def silent(*a, stats=None, **k):
        stats["unanswered"] = 4
        return normal(*a, **k)
    with monkeypatch.context() as patch:
        patch.setattr(plmod, "route_all_sentences", silent)
        with pytest.raises(RuntimeError, match="画像を作る前に止めました（6 文のうち 4 文）"):
            studio.run()
    assert not [c for c in studio.calls if c.startswith("draw") or c == "prompt"]
    assert not (studio.dir / "routes.json").exists()  # 簡易の振り分けを、再開した時に使い回さない
    studio.run(resume=True)
    assert {"route", "draw1", "draw2", "draw4"} <= set(studio.calls)


def test_it_stops_before_paid_images_when_the_prompter_gets_no_answers(studio, monkeypatch):
    normal = plmod.generate_all_prompts

    def silent(client, rows, stats=None, **k):
        stats["unanswered"] = len(rows)
        return normal(client, rows, **k)
    with monkeypatch.context() as patch:
        patch.setattr(plmod, "generate_all_prompts", silent)
        with pytest.raises(RuntimeError, match="画像の指示文づくりのAIが応答しなかったため"):
            studio.run()
    assert not [c for c in studio.calls if c.startswith("draw")]
    assert not (studio.dir / "prompts.json").exists()
    studio.run(resume=True)
    assert "route" not in studio.calls and {"prompt", "draw1"} <= set(studio.calls)  # できた工程は使い回す


@pytest.mark.parametrize("missing, stops", [(3, False), (4, True)])
def test_half_of_the_answers_is_enough_to_go_on(missing, stops):
    if stops:
        with pytest.raises(RuntimeError):
            plmod.SentencePipeline._stop_if_ai_is_silent("分類", missing, 6)
    else:
        plmod.SentencePipeline._stop_if_ai_is_silent("分類", missing, 6)
    plmod.SentencePipeline._stop_if_ai_is_silent("分類", 0, 0)


def _with_simple_prompts(studio, monkeypatch, numbers):
    """この番号の文だけ、AI の答えが間に合わず簡易の指示文になったことにする。頼んだ文の番号を返す。"""
    normal, asked = plmod.generate_all_prompts, []

    def some(client, rows, stats=None, **k):
        asked.append([r["no"] for r in rows])
        out = normal(client, rows, **k)
        return [{**r, "prompt_fallback": True} if r["no"] in numbers else r for r in out]
    monkeypatch.setattr(plmod, "generate_all_prompts", some)
    return asked


def test_simple_prompts_are_counted_and_marked(studio, monkeypatch):
    _with_simple_prompts(studio, monkeypatch, {2, 4})
    manifest = studio.run()
    assert manifest["simple_prompts"] == 2
    assert {no for no, r in studio.rows().items() if r.get("prompt_fallback")} == {2, 4}
    body = appmod._job_done_message("j", {"status": "completed", "title": "t", "generated": 4, "total_sentences": 6,
                                          "failed": 1, "simple_prompts": 2}, [], None)
    assert "描けなかった 1 枚" in body and "簡易の指示で描いた絵が 2 枚" in body


def test_a_resume_asks_again_only_for_simple_prompts_without_an_image(studio, monkeypatch):
    numbers = {1, 2}
    asked = _with_simple_prompts(studio, monkeypatch, numbers)
    with pytest.raises(job_control.JobCancelled):
        studio.run(stop_at="draw1")  # 1は描けた。2・4 はまだ
    assert asked == [[1, 2, 4]]
    asked.clear()
    numbers.clear()
    manifest = studio.run(resume=True)
    assert asked[0] == [2]  # 描けた1は頼み直さない。4 は前の指示文を使う
    assert manifest["simple_prompts"] == 1 and studio.rows()[1]["prompt_fallback"]
    saved = json.loads((studio.dir / "prompts.json").read_text(encoding="utf-8"))["rows"]
    assert [r["no"] for r in saved] == [1, 2, 4]


# ===== 再起動で止まった回 =====
@pytest.fixture
def isolated(tmp_path, monkeypatch):
    out = tmp_path / "outputs"
    out.mkdir()
    for name, value in (("OUTPUT_DIR", out), ("OUTPUT_ROOT", tmp_path), ("_QUEUE", []), ("_RUNNING", {"job_id": None}),
                        ("_jobs", {}), ("_GENERATION_SLOT", threading.Lock()), ("_notify_job_done", lambda *a, **k: None)):
        monkeypatch.setattr(appmod, name, value)
    monkeypatch.setattr(restart_followup, "_cache", {"at": 0.0, "key": None, "rows": []})
    monkeypatch.delenv("AUTO_RESUME_INTERRUPTED", raising=False)
    return out


def _job(out, job_id, status="running", minutes=5, **extra):
    """前のプロセスが残した回。minutes 分前が、止まる前の最後の記録。"""
    folder = out / job_id
    (folder / "images").mkdir(parents=True)
    (folder / "manuscript.txt").write_text("て" * 200, encoding="utf-8")
    (folder / "job.json").write_text(json.dumps({
        "status": status, "channel_id": "keizai", "title": f"題{job_id[-2:]}", "creator": "担当A",
        "updated_at": (datetime.now() - timedelta(minutes=minutes)).isoformat(), **extra}, ensure_ascii=False), encoding="utf-8")
    return folder


def _follow_up(monkeypatch, **kwargs):
    """後始末を走らせる。戻り値は（生成を始めた回の番号, 送った知らせ, 後始末の結果）。"""
    started, sent = [], []
    monkeypatch.setattr(appmod, "_run_pipeline_body", lambda job_id, *a, **k: started.append((job_id, a[17])) or time.sleep(0.1))
    monkeypatch.setattr(appmod, "_post_notice", lambda room, body, about: sent.append((room, body)) or True)
    done = restart_followup.follow_up(appmod, sleep=lambda s: time.sleep(0.01), **kwargs)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and (appmod._QUEUE or appmod._RUNNING["job_id"] or
                                           len(started) < sum(what == "resumed" for _, what in done)):
        time.sleep(0.02)
    return started, sent, done


def test_jobs_stopped_by_a_restart_go_on_by_themselves_in_order(isolated, monkeypatch):
    _job(isolated, "20261223_090000_wait01", "queued", minutes=9)
    _job(isolated, "20261223_100000_run001", "running", minutes=2)
    _job(isolated, "20261223_080000_done01", "completed")
    assert deploy_guard.interrupt_orphaned_jobs(isolated) == ["20261223_090000_wait01", "20261223_100000_run001"]
    before = json.loads((isolated / "20261223_100000_run001/job.json").read_text(encoding="utf-8"))
    assert before["status"] == "interrupted" and before["recovery_previous_status"] == "running"

    started, sent, done = _follow_up(monkeypatch)
    # 作っていた回が先、順番待ちだった回が次。どちらも「再開」の印（resume=True）で始まる
    assert started == [("20261223_100000_run001", True), ("20261223_090000_wait01", True)]
    assert [what for _, what in done] == ["resumed", "resumed"]
    room, body = sent[0]
    assert len(sent) == 1 and room == "437763937"  # 部屋ごとに1通
    assert "止まった回を、続きから作っています" in body and "「題01」（担当Aさん）" in body and "操作は要りません" in body
    assert "/progress/20261223_100000_run001" in body
    assert restart_followup.just_stopped(appmod) == []  # もう一度呼んでも二重に始めない


def test_a_job_that_stops_again_waits_for_a_person(isolated, monkeypatch):
    """同じ所で落ち続けないよう、自動で続きを始めるのは1度だけ。人が再開した後は、また1度だけ。"""
    job = "20261223_100000_run001"
    _job(isolated, job, auto_resumed_at="2026-12-23T10:00:00", restart_followed_up="2026-12-23T10:00:00")
    deploy_guard.interrupt_orphaned_jobs(isolated)
    started, sent, done = _follow_up(monkeypatch)
    assert started == [] and "もう一度止まりました" in done[0][1]
    assert "作りかけの回が止まりました" in sent[0][1] and "残りの生成を再開" in sent[0][1]

    with appmod.app.test_client() as client:
        with client.session_transaction() as session:
            session["authenticated"] = True
        assert client.post(f"/api/resume/{job}").status_code == 200
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (appmod._QUEUE or appmod._RUNNING["job_id"] or not started):
        time.sleep(0.02)
    assert started == [(job, True)] and appmod._get_job_state(job)["auto_resumed_at"] == ""


@pytest.mark.parametrize("case, reason", [("old", "時間がたっています"), ("off", "止めてあります"), ("full", "空き容量"),
                                          ("closed", "更新の準備が続いています"), ("short", "短すぎる")])
def test_reasons_not_to_go_on_by_itself(isolated, monkeypatch, case, reason):
    folder = _job(isolated, "20261223_100000_run001", minutes=300 if case == "old" else 5)
    if case == "off":
        monkeypatch.setenv("AUTO_RESUME_INTERRUPTED", "0")
    if case == "full":
        monkeypatch.setattr(material_store, "storage_status", lambda root: {"level": "full", "message": ""})
    if case == "short":
        (folder / "manuscript.txt").write_text("短い", encoding="utf-8")
    deploy_guard.interrupt_orphaned_jobs(isolated)
    started, sent, done = _follow_up(monkeypatch, resume=case != "closed")
    assert started == [] and reason in done[0][1] and reason in sent[0][1]
    assert appmod._get_job_state(folder.name)["status"] == "interrupted"  # 人が再開できる状態のまま


def test_a_job_told_to_stop_before_the_restart_stays_stopped(isolated, monkeypatch):
    folder = _job(isolated, "20261223_100000_run001", cancel_requested_at="2026-12-23T10:00:00")
    deploy_guard.interrupt_orphaned_jobs(isolated)
    started, sent, done = _follow_up(monkeypatch)
    assert (started, sent, done) == ([], [], [(folder.name, "cancelled")])
    assert appmod._get_job_state(folder.name)["status"] == "cancelled"


def test_a_failed_notice_is_retried_and_never_breaks_the_follow_up(isolated, monkeypatch):
    waits, answers = [], [OSError("down"), OSError("down"), True]

    def post(room, body, about):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(appmod, "_post_notice", post)
    job = ("20261223_100000_run001", {"title": "題", "creator": ""}, "")
    assert restart_followup._notify(appmod, "437763937", [job], waits.append) is True
    assert waits == [30, 120] and answers == []


def test_home_lists_jobs_that_are_still_stopped(isolated, monkeypatch):
    _job(isolated, "20261223_100000_fail01", "error", minutes=60, message="AI が応答しませんでした", api_key="secret-value")
    _job(isolated, "20261223_110000_fail02", "interrupted", minutes=5)
    _job(isolated, "20261223_120000_human1", "cancelled")
    _job(isolated, "20261210_120000_oldone", "error", minutes=60 * 24 * 5)
    (_job(isolated, "20261223_130000_ready1", "error") / "manifest.json").write_text("{}", encoding="utf-8")
    rows = restart_followup.stopped_jobs(appmod)
    assert [r["id"] for r in rows] == ["20261223_110000_fail02", "20261223_100000_fail01"]  # 新しい順
    assert rows[1]["message"] == "AI が応答しませんでした" and rows[1]["channel"] and "secret-value" not in str(rows)
    # 控えを作った後に再開した回は、すぐに一覧から外れる
    appmod._set_job_state("20261223_110000_fail02", status="queued")
    assert [r["id"] for r in restart_followup.stopped_jobs(appmod)] == ["20261223_100000_fail01"]


def test_a_queue_error_does_not_leave_the_job_waiting_forever(isolated, monkeypatch):
    _job(isolated, "20261223_100000_run001", "queued")
    appmod._GENERATION_SLOT.acquire()  # 別の回が動いている
    monkeypatch.setattr(appmod, "_queue_message", lambda job_id: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        appmod._run_pipeline_thread("20261223_100000_run001")
    state = appmod._get_job_state("20261223_100000_run001")
    assert state["status"] == "interrupted" and "残りの生成を再開" in state["message"] and appmod._QUEUE == []


# ===== 独立した点検で見つかった重なり（2026-12-23） =====
def _press(path):
    with appmod.app.test_client() as client:
        with client.session_transaction() as session:
            session["authenticated"] = True
        return client.post(path)


def test_a_job_resumed_by_a_person_is_not_taken_for_a_stopped_one(isolated, monkeypatch):
    """止める→再開→順番待ちの間に再起動。前に止めた印が残っていて、黙って「中止」になっていた。"""
    job = "20261223_100000_run001"
    _job(isolated, job, "cancelled", cancel_requested_at="2026-12-23T09:00:00")
    with monkeypatch.context() as patch:
        patch.setattr(appmod.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
        assert _press(f"/api/resume/{job}").status_code == 200  # ほかの回の順番待ち
    assert appmod._get_job_state(job)["cancel_requested_at"] == ""
    appmod._jobs.clear()
    deploy_guard.interrupt_orphaned_jobs(isolated)
    started, sent, done = _follow_up(monkeypatch)
    assert started == [(job, True)] and done == [(job, "resumed")] and len(sent) == 1


def test_a_waiting_job_goes_on_again_after_another_restart(isolated, monkeypatch):
    """順番待ちだった回は、落ちた原因ではない。次の再起動の後も、また自動で続ける。"""
    _job(isolated, "20261223_090000_wait01", "queued")
    _job(isolated, "20261223_100000_run001", "running")
    deploy_guard.interrupt_orphaned_jobs(isolated)
    _follow_up(monkeypatch)
    assert appmod._get_job_state("20261223_100000_run001")["auto_resumed_at"]
    assert not appmod._get_job_state("20261223_090000_wait01").get("auto_resumed_at")


def test_one_broken_record_does_not_stop_the_others(isolated, monkeypatch):
    broken = _job(isolated, "20261223_100000_run001", minutes=9)
    _job(isolated, "20261223_110000_run002", minutes=2)
    (broken / "material_context.json").write_text("{", encoding="utf-8")
    deploy_guard.interrupt_orphaned_jobs(isolated)
    started, sent, done = _follow_up(monkeypatch)
    assert started == [("20261223_110000_run002", True)] and "記録を読めない" in dict(done)[broken.name]
    assert len(sent) == 1 and "記録を読めない" in sent[0][1] and "題02" in sent[0][1]
    r = _press(f"/api/resume/{broken.name}")
    assert r.status_code == 400 and "記録を読めない" in r.get_json()["error"]


def test_going_on_waits_for_a_single_redraw_and_a_person_is_told(isolated, monkeypatch):
    """1枚を直している間に続きが始まると、同じ場面を2度描き、直した絵が上書きで消えていた。"""
    job = "20261223_100000_run001"
    _job(isolated, job)
    deploy_guard.interrupt_orphaned_jobs(isolated)
    inside, finish, answers = threading.Event(), threading.Event(), []

    @appmod._one_picture
    def redraw(job_id, no):
        inside.set()
        assert finish.wait(10)
        return "done"
    monkeypatch.setattr(appmod, "_busy_reply", lambda: "busy")
    thread = threading.Thread(target=lambda: answers.append(redraw(job, 1)))
    thread.start()
    assert inside.wait(5)
    r = _press(f"/api/resume/{job}")
    assert r.status_code == 409 and "作り直している途中" in r.get_json()["error"]
    with appmod.app.app_context():
        reply, code = redraw(job, 1)  # 二人が同じ場面を同時に頼んでも、2枚分は描かない
        assert code == 409 and "いま作り直しています" in reply.get_json()["error"]
    with appmod.app.test_client() as client:
        with client.session_transaction() as session:
            session["authenticated"] = True
        assert "作り直している途中" in client.delete(f"/api/jobs/{job}").get_json()["error"]
    threading.Timer(0.2, finish.set).start()
    started, _, done = _follow_up(monkeypatch)
    thread.join()
    assert answers == ["done"] and started == [(job, True)] and done == [(job, "resumed")]
    assert not appmod._REDRAWING and not appmod._REDRAWING_SCENES
    appmod._QUEUE.append(job)
    assert redraw(job, 1) == "busy"  # 順番待ちに入った後は、1枚の直しの側が断る


@pytest.mark.parametrize("tidy", ["works", "fails"])
def test_the_start_waits_for_writing_and_a_failed_tidying_does_not_stop_the_rest(isolated, monkeypatch, tidy):
    """「読むだけ」で始まった版は、解けてから片付ける。片付けられなくても、止まった回の続きは始める。"""
    _job(isolated, "20261223_100000_run001")
    deploy_guard.interrupt_orphaned_jobs(isolated)
    order, closed = [], [True, True, True]

    def read_only():
        order.append("closed" if closed else "open")
        return bool(closed and closed.pop())

    def clear(folder, before):
        assert folder == isolated and before <= time.time()
        order.append("tidy")
        if tidy == "fails":
            raise OSError("disk")
        return 2
    for name in ("START_DELAY", "WAIT_FOR_INTAKE"):
        monkeypatch.setattr(restart_followup, name, 0.01)
    monkeypatch.setattr(restart_followup.job_recovery, "clear_leftovers", clear)
    monkeypatch.setattr(restart_followup, "follow_up", lambda module, resume: order.append("go on") or [])
    monkeypatch.setattr(appmod, "_deploy_guard", None, raising=False)
    restart_followup.start(appmod, read_only).join(10)
    assert order.index("tidy") > order.index("open") and order[-1] == "go on" and order.count("tidy") == 1


def test_a_replacement_cannot_start_while_jobs_are_being_put_back(tmp_path):
    guard = deploy_guard.DeployGuard(lambda e, s: [], tmp_path, "test-only", "b" * 40, "one", lambda: False)
    with guard.hold() as may_start:
        assert may_start and not guard.drain("a" * 40)["ready"]
    assert guard.drain("a" * 40)["ready"]
    with guard.hold() as may_start:  # もう受付を閉じている
        assert not may_start
    assert guard.background == 0


def test_photo_substitutes_are_not_drawn_from_a_simple_prompt(studio, monkeypatch):
    """写真の代わりの絵も、AI の答えが無ければ料金をかけずに残し、1枚ずつ指示文から作り直せる。"""
    normal = plmod.generate_all_prompts

    def silent(client, rows, stats=None, **k):
        out = normal(client, rows, **k)
        if [r["no"] for r in rows] == [5]:
            stats.update(silent=[5], unanswered=1)
            out = [{**r, "prompt_fallback": True} for r in out]
        return out
    monkeypatch.setattr(plmod, "generate_all_prompts", silent)
    manifest = studio.run()
    row = studio.rows()[5]
    assert "draw5" not in studio.calls and row["status"] == "failed" and "作り直す" in row["error"] and row["prompt_fallback"]
    assert manifest["failed"] == 1 and manifest["generated"] == 3


def test_prompter_names_the_sentences_without_an_answer(monkeypatch):
    def answer(client, batch, *a):
        if batch[0]["no"] == 1:
            raise AIUnavailable("down")
        return [{"no": r["no"], "prompt": "good", "type": "diagram"} for r in batch]
    monkeypatch.setattr(prompter, "generate_prompts_batch", answer)
    stats = {}
    prompter.generate_all_prompts(object(), _rows(prompter.BATCH_SIZE + 2), title="題", stats=stats, max_workers=2)
    assert stats == {"silent": list(range(1, prompter.BATCH_SIZE + 1)), "unanswered": prompter.BATCH_SIZE}
