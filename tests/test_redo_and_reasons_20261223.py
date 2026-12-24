"""一時的な失敗の描き直し（1回だけ）・失敗の理由・腕と手の検品の打ち切り（2026-12-23 [studio-brushup-20261223]）。"""
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import generator  # noqa: E402
import image_errors  # noqa: E402
import job_control  # noqa: E402
import limb_qa  # noqa: E402
import pipeline as plmod  # noqa: E402
from test_stop_and_resume import Studio  # noqa: E402


@pytest.fixture
def studio(tmp_path, monkeypatch):
    s = Studio(tmp_path, monkeypatch)
    s.failures, s.groups = {}, []
    normal = s.generate

    def generate(**kw):
        s.groups.append((kw["provider"], [p["index"] for p in kw["prompts"]], kw["concurrency"]))
        out = []
        for prompt in kw["prompts"]:
            errors = s.failures.get(prompt["index"]) or []
            if errors and not job_control.requested(s.dir):
                error = errors.pop(0)
                s.at(f"fail{prompt['index']}")
                kw["progress_callback"]({"index": prompt["index"], "status": "failed", "error": error})
                out.append({"index": prompt["index"], "filename": None, "success": False, "error": error})
            else:
                out += normal(**{**kw, "prompts": [prompt]})
        return out
    monkeypatch.setattr(plmod, "run_parallel_generation", generate)
    monkeypatch.setattr(plmod.SentencePipeline, "REDO_WAIT", 0.0)
    yield s
    job_control.clear(s.dir)


def test_a_brief_failure_is_drawn_once_more(studio):
    studio.failures = {2: ["timeout (> 100s)"], 5: ["503 UNAVAILABLE"]}
    manifest = studio.run()
    rows = studio.rows()
    assert studio.calls.count("draw2") == studio.calls.count("draw5") == 1
    assert manifest["failed"] == 0 and rows[2]["status"] == "ok" and rows[2]["error"] == "" and rows[2]["filename"] == "2.png"
    assert "review2" in studio.calls  # 描き直した絵も見直す


def test_it_is_drawn_again_only_once_and_other_failures_are_left_alone(studio):
    studio.failures = {1: ["safety blocked: x"], 2: ["429 RESOURCE_EXHAUSTED", "429 RESOURCE_EXHAUSTED", "timeout"]}
    manifest = studio.run()
    assert studio.calls.count("fail2") == 2 and studio.calls.count("fail1") == 1
    assert manifest["failed"] == 2 and {n for n, r in studio.rows().items() if r["status"] == "failed"} == {1, 2}


def test_many_failures_are_not_drawn_again(studio, monkeypatch):
    monkeypatch.setattr(plmod.SentencePipeline, "REDO_FLOOR", 1)
    studio.failures = {1: ["timeout"], 2: ["timeout"], 4: ["timeout"]}
    assert studio.run()["failed"] == 3 and not [c for c in studio.calls if c in {"draw1", "draw2", "draw4"}]


def test_stopping_while_waiting_does_not_spend_money(studio, monkeypatch):
    studio.failures = {2: ["timeout"]}
    monkeypatch.setattr(plmod.SentencePipeline, "REDO_WAIT", 30.0)
    threading.Timer(1.0, lambda: job_control.request(studio.dir)).start()
    started = time.monotonic()
    with pytest.raises(job_control.JobCancelled):
        studio.run()
    assert time.monotonic() - started < 15 and "draw2" not in studio.calls


def test_pictures_are_grouped_by_the_maker(studio):
    """種類が交互に並ぶ回でも、生成先ごとに1回で頼む（以前は隣り合う分だけで、1枚ずつになっていた）。"""
    def alternate(client, rows, **k):
        return [{**r, "prompt": "p", "type": "diagram" if r["no"] % 2 else "illustration", "allowed_terms": []} for r in rows]
    plmod.generate_all_prompts, keep = alternate, plmod.generate_all_prompts
    try:
        studio.run(type_providers={"diagram": "gpt-image", "illustration": "nanobanana"}, openai_key="dummy")
    finally:
        plmod.generate_all_prompts = keep
    first = [group for group in studio.groups if 5 not in group[1]]
    assert len(first) == 2 and {provider for provider, _, _ in first} == {"gpt-image", "nanobanana"}


@pytest.mark.parametrize("raw, again", [
    ("timeout (> 100s)", True), ("429 rate limit", True), ("text only: sorry", True), ("Connection reset by peer", True),
    ("429 insufficient_quota", False), ("safety blocked: x", False), ("invalid OpenAI API key: 401", False),
    ("content policy blocked: 500", False), ("画像の保存先の空きがありません", False), ("", False), ("generate failed", False)])
def test_only_brief_failures_are_worth_another_try(raw, again):
    assert image_errors.brief(raw) is again


@pytest.mark.parametrize("raw, waits", [("Error code: 429 - insufficient_quota", []), ("Error code: 429 - Rate limit reached", [12]),
                                        ("rate_limit_exceeded", [12]), ("Failed to generate image", [3])])
def test_waiting_only_when_time_may_heal_it(monkeypatch, tmp_path, raw, waits):
    """料金の上限は待っても直らない。1枚ごとに12秒待つと、残り全部でずっと待つことになる（2026-12-24）。"""
    slept = []

    def refuse(**kwargs):
        raise RuntimeError(raw)
    monkeypatch.setattr(generator, "time", SimpleNamespace(sleep=slept.append, time=lambda: 0))
    client = SimpleNamespace(images=SimpleNamespace(generate=refuse))
    done, error = generator._sync_generate_image_openai(client, "a map", tmp_path / "1.png")
    assert not done and image_errors.plain(error) == image_errors.plain(raw) and slept == waits * generator.MAX_RETRIES


def test_the_reason_is_still_told_after_the_message_is_cut():
    """料金の上限の文は、見分けの言葉が200字より後ろにある。切った後も「混雑」と間違えない（2026-12-24）。"""
    quota = ("Error code: 429 - {'error': {'message': 'You exceeded your current quota, please check your plan and billing details. For more "
             "information on this error, read the docs: https://platform.openai.com/docs/guides/error-codes/api-errors.', "
             "'type': 'insufficient_quota', 'param': None, 'code': 'insufficient_quota'}}")
    assert quota.index("insufficient_quota") > 200
    kept = image_errors.short(quota)
    assert kept.startswith("insufficient_quota: Error code: 429") and len(kept) < 230
    for text in (quota, kept):
        assert image_errors.lasting(text) and not image_errors.busy(text) and not image_errors.brief(text)
        assert "利用枠（料金）の上限" in image_errors.plain(text)
    crowded = "Error code: 429 - Rate limit reached for images per minute. " + "x" * 300
    assert image_errors.short(crowded) == crowded[:200] and image_errors.busy(crowded) and image_errors.brief(crowded)
    assert not image_errors.lasting(crowded) and image_errors.short(None) == image_errors.short("  ") == ""
    # 言葉がもう先頭の200字に入っている時は、二重に付けない
    assert image_errors.short("429 insufficient_quota " + "y" * 300).count("insufficient_quota") == 1


def test_a_finished_job_stays_finished_when_the_table_cannot_be_written(studio, monkeypatch):
    monkeypatch.setattr(plmod.SentencePipeline, "_write_csv", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    assert studio.run()["failed"] == 0 and (studio.dir / "manifest.json").exists() and (studio.dir / "result.html").exists()


# ===== 腕・手の検品 =====
def _limbs(studio, monkeypatch, verdict):
    judged = []

    def check(path, reference="", job_id=""):
        judged.append(int(Path(path).stem))
        return verdict(judged[-1])
    monkeypatch.setattr(limb_qa, "check_limbs", check)
    studio.pipe._closed = False  # 作り終えた回の検品だけを、もう一度動かす（ふだんは作り終えた後に裏の処理を動かさない）
    return judged


def test_the_limb_check_gives_up_when_the_judges_do_not_answer(studio, monkeypatch):
    studio.run()
    gave_up = threading.Event()

    def no_answer(no):
        if len(judged) > studio.pipe.REVIEW_GIVE_UP:  # 打ち切った後に始まった分を数える。混んだ器で一瞬止まっても、先へ進みすぎない
            gave_up.wait(10), time.sleep(0.5)
        return {"ok": None, "problems": [], "judges": [{"problems": ["判定できず（worker_unavailable）"]}]}
    judged = _limbs(studio, monkeypatch, no_answer)
    targets = [{"index": 1, "type": "illustration", "prompt": "p"}]
    many = [dict(targets[0], index=n) for n in range(1, 41)]
    for n in range(1, 41):
        (studio.dir / "images" / f"{n}.png").write_bytes((studio.dir / "images" / "1.png").read_bytes())
    studio.pipe.limb_check, logs = True, []
    studio.pipe._log = lambda kind, text, *a: logs.append(text) or ("打ち切りました" in text and gave_up.set())
    studio.pipe._check_limbs([{"success": True, "index": n} for n in range(1, 41)], many, keys=("k", "k"))
    assert len(judged) <= studio.pipe.REVIEW_GIVE_UP + 2 * studio.pipe.LIMB_PARALLEL and any("打ち切りました" in text for text in logs)


def test_broken_limbs_are_still_redrawn(studio, monkeypatch):
    studio.run()
    seen = []

    def verdict(no):
        seen.append(no)
        return {"ok": seen.count(1) > 1 or no != 1, "problems": ["手が3つある"] if no == 1 and seen.count(1) == 1 else []}
    _limbs(studio, monkeypatch, verdict)
    studio.pipe.limb_check = True
    drawn = []

    def draw(**kw):
        drawn.append([p["index"] for p in kw["prompts"]])
        return [{"success": True, "index": p["index"]} for p in kw["prompts"]]
    monkeypatch.setattr(plmod, "run_parallel_generation", draw)
    targets = [{"index": n, "type": "illustration", "prompt": "p"} for n in (1, 2)]
    studio.pipe._check_limbs([{"success": True, "index": n} for n in (1, 2)], targets, keys=("k", "k"))
    assert drawn == [[1]] and sorted(seen) == [1, 1, 2]
    assert studio.pipe._rows_state[1]["verify_reason"] == "腕・手の崩れを作り直し済み"


# ===== 画面と知らせ =====
def test_the_notice_and_the_screen_say_why(studio, monkeypatch):
    rows = [{"no": n, "status": "failed", "error": "safety blocked: x"} for n in range(1, 11)] + [
        {"no": 20, "status": "failed", "error": "timeout"}, {"no": 21, "status": "ok", "error": ""}]
    body = appmod._job_done_message("j", {"status": "completed", "title": "t", "generated": 4, "total_sentences": 20, "failed": 11}, rows, None)
    assert "描けなかった 11 枚" in body and "安全の決まり" in body and "№1・2・3・4・5・6・7・8ほか" in body and "№20" in body
    assert "safety" not in body
    (studio.dir / "rows_progress.json").write_text(json.dumps({"rows": rows, "updated_at": "x"}), encoding="utf-8")
    with appmod.app.test_client() as client:
        with client.session_transaction() as session:
            session["authenticated"] = True
        shown = client.get(f"/api/rows/{studio.dir.name}").json
    assert shown["updated_at"] == "x" and "安全の決まり" in shown["rows"][0]["error"] and shown["rows"][0]["error_detail"] == "safety blocked: x"
    assert shown["rows"][-1] == rows[-1]


def test_a_program_error_is_not_shown_to_the_staff():
    assert image_errors.run_message(KeyError("route")).startswith("画像づくりの途中で思わぬエラー")
    assert image_errors.run_message(RuntimeError("AIが応答しなかったため、画像を作る前に止めました")) == "AIが応答しなかったため、画像を作る前に止めました"


# ===== 時間の上限を過ぎてから届いた絵（独立した点検・2026-12-23） =====
def _late(monkeypatch, tmp_path, prompts, *, wait=0.4, limit=0.1, budget=None, answer=(True, ""), **options):
    """描くのに wait 秒かかる画像 AI。戻り値は（結果, 進み具合の知らせ, 描いた回数, 出来た絵の場所）。"""
    calls, seen = [], []

    def slow(self, prompt, path, *a, **k):
        calls.append(path.name)
        time.sleep(wait)
        if answer[0]:
            Image.new("RGB", (64, 36), "blue").save(path)
        return answer
    monkeypatch.setattr(generator.ParallelImageGenerator, "_dispatch_sync_generate", slow)
    monkeypatch.setattr(generator, "PER_IMAGE_HARD_TIMEOUT", limit)
    if budget is not None:
        monkeypatch.setattr(generator, "min", lambda *a: budget if a[0] == 3600 else min(*a), raising=False)
    images = tmp_path / "job" / "images"
    results = generator.run_parallel_generation(prompts, images, provider="gpt-image", openai_api_key="stub",
                                                progress_callback=seen.append, **options)
    return results, seen, calls, images


def test_a_picture_that_arrives_late_is_used_instead_of_paid_twice(monkeypatch, tmp_path):
    captions = []
    monkeypatch.setattr(generator, "add_image_caption", lambda path: captions.append(path.name))
    results, seen, calls, images = _late(monkeypatch, tmp_path, [
        {"index": 7, "prompt": "p", "type": "realphoto", "section": "第1章"}], realphoto_watermark=True)
    assert calls == ["7.png"] and [(r["success"], r["filename"], r["error"], r["section"]) for r in results] == [(True, "7.png", "", "第1章")]
    assert captions == ["7.png"]  # 遅れて届いた絵にも「イメージ」を焼き込む
    assert [e["status"] for e in seen] == ["generating", "failed", "ok"] and seen[-1]["error"] == ""
    assert (seen[-1]["completed_total"], seen[-1]["failed_total"]) == (1, 0)
    assert (images / "7.png").is_file()


def test_a_late_failure_stays_a_failure(monkeypatch, tmp_path):
    results, seen, calls, _ = _late(monkeypatch, tmp_path, [{"index": 1, "prompt": "p", "type": "diagram"}], answer=(False, "503 UNAVAILABLE"))
    assert calls == ["1.png"] and results[0]["success"] is False and results[0]["error"].startswith("timeout (>")
    assert [e["status"] for e in seen] == ["generating", "failed"]


def test_pictures_cut_off_by_the_whole_time_limit_are_used_too(monkeypatch, tmp_path):
    """全体の時間の上限で打ち切った時も、描き終わった絵は使い、始めていない絵だけを失敗にする。"""
    results, seen, calls, _ = _late(monkeypatch, tmp_path, [{"index": n, "prompt": "p", "type": "diagram"} for n in (1, 2)],
                                    wait=0.5, limit=30, budget=0.15, concurrency=1)
    assert calls == ["1.png"] and [r["success"] for r in results] == [True, False]
    assert results[1]["error"] == "時間上限により打ち切り" and seen[-2]["status"] == "ok" and seen[-1]["status"] == "failed"


def test_the_row_keeps_no_time_limit_message_once_the_picture_is_used(studio, monkeypatch):
    normal = plmod.run_parallel_generation

    def generate(**kw):
        for prompt in kw["prompts"]:
            kw["progress_callback"]({"index": prompt["index"], "status": "failed", "error": "timeout (> 100s)"})
        return normal(**kw)
    monkeypatch.setattr(plmod, "run_parallel_generation", generate)
    manifest = studio.run()
    assert manifest["failed"] == 0 and {r.get("error") or "" for r in studio.rows().values()} == {""}
