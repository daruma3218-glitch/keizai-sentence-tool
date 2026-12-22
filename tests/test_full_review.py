"""最初の一括生成を全部見直し、描き直した絵ももう一度見直す（2026-12-22 社長「作って本番に入れて」）。

「消費税２」では図解84枚のうち、描き直した29枚が未確認のまま、12枚が時間切れ、グラフにできず図解に回した18枚は
見直しの対象に入っていなかった。判定役も画像生成も偽物で動かす。
"""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline as plmod  # noqa: E402
import verifier  # noqa: E402
from test_style_check import _bad, _pipe, _png, _setup_flag_check  # noqa: E402


def bad(reason, hint="Fix the number.", tags=("factual_risk",)):
    return {"ok": False, "verified": True, "reason": reason, "fix_hint": hint, "issue_tags": list(tags),
            "style_ok": True, "style_score": 5}


def diagrams(*numbers):
    return tuple({"index": n, "type": "diagram", "prompt": f"D{n}.", "excerpt": str(n), "allowed_terms": []} for n in numbers)


def test_redrawn_diagrams_are_reviewed_again(tmp_path, monkeypatch):
    verdicts = {(11, 1): bad("矢印が逆"), (12, 1): bad("数字が違う"), (12, 2): bad("数字がまだ違う"),
                (13, 1): bad("直し方が不明", hint="")}
    pipe, results, targets, generated, seen = _setup_flag_check(
        tmp_path, monkeypatch, verdicts, extra_targets=diagrams(11, 12, 13, 14))
    pipe._verify_and_fix(results, targets, "g", "o", theme="T")
    assert sorted(no for no, *_ in seen) == [11, 11, 12, 12, 13, 14]
    assert [sorted(p["index"] for p in prompts) for prompts, _ in generated] == [[11, 12]]  # 描き直しは1回だけ
    rows = pipe._rows_state
    assert rows[11]["verify_status"] == "pass" and rows[11]["verify_issue"] is False and rows[11]["verify_fixed"] is True
    assert rows[12]["verify_status"] == "needs_fix" and rows[12]["verify_reason"] == "1回描き直しても残った点: 数字がまだ違う"
    assert rows[13]["verify_status"] == "needs_fix" and rows[14]["verify_status"] == "pass"
    assert {row["status"] for row in rows.values()} == {"ok"}


@pytest.mark.parametrize("how", ["reported", "crashed"])
def test_a_failed_redraw_keeps_the_original_image_usable(tmp_path, monkeypatch, how):
    pipe, results, targets, _, _ = _setup_flag_check(
        tmp_path, monkeypatch, {(11, 1): bad("矢印が逆")}, gen_ok=False, extra_targets=diagrams(11))
    if how == "crashed":
        def crash(**kw):
            raise RuntimeError("network")
        monkeypatch.setattr(plmod, "run_parallel_generation", crash)
        with pytest.raises(RuntimeError):  # 呼び出し元（Phase 3b）が受けて先へ進む
            pipe._verify_and_fix(results, targets, "g", "o")
    else:
        pipe._verify_and_fix(results, targets, "g", "o")
    row = pipe._rows_state[11]
    assert row["status"] == "ok" and row["filename"] == "11.png"
    assert row["verify_status"] == "needs_fix" and row["verify_reason"] == "描き直せず元の画像のまま: 矢印が逆"


def test_illustrations_are_redrawn_only_for_wrong_text_or_facts(tmp_path, monkeypatch):
    verdicts = {(1, 1): bad("看板の数字が違う", tags=("unreadable_text",)),
                (2, 1): bad("伝わりにくい", tags=("missing_key_element", "weak_structure")),
                (3, 1): {**_bad(2), "ok": False, "reason": "数字も違う", "fix_hint": "x", "issue_tags": ["factual_risk"]}}
    pipe, results, targets, generated, seen = _setup_flag_check(tmp_path, monkeypatch, verdicts)
    pipe._flag_check_ai_images(results, targets, keys=("g", "o"))
    # 3 は画風の作り直しだけ（同じ絵を2回描かない）、1 は文字の誤り、2 は⚠だけ
    assert [[p["index"] for p in prompts] for prompts, _ in generated] == [[3], [1]]
    assert pipe._rows_state[1]["verify_status"] == "pass" and pipe._rows_state[2]["verify_status"] == "needs_fix"
    # 描き直した後も画風を見る
    assert [ref for no, ref, _ in seen if no == 1] == [seen[0][1]] * 2 and seen[0][1]


def test_every_ai_image_goes_through_exactly_one_review(tmp_path, monkeypatch):
    """グラフ・地図にできず AI に回した絵は、種類の名前が chart / map のまま残る。どちらの見直しからも漏らさない。"""
    import router
    kinds = [*router.AI_ROUTES, "decorative"]
    extra = tuple({"index": 20 + i, "type": kind, "prompt": "p", "excerpt": kind, "allowed_terms": []}
                  for i, kind in enumerate(kinds))
    pipe, results, targets, _, seen = _setup_flag_check(tmp_path, monkeypatch, {}, extra_targets=extra)
    pipe._verify_and_fix(results, targets, "g", "o")
    diagrams_seen = [no for no, *_ in seen]
    pipe._flag_check_ai_images(results, targets, keys=("g", "o"))
    assert sorted(no for no, *_ in seen) == sorted(t["index"] for t in targets)
    assert sorted(diagrams_seen) == sorted(t["index"] for t in targets if t["type"] in ("diagram", "chart"))
    assert {row["verify_status"] for row in pipe._rows_state.values()} == {"pass"}


def test_text_redraws_are_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(plmod.SentencePipeline, "STYLE_FIX_MAX", 2)
    pipe, results, targets, generated, _ = _setup_flag_check(
        tmp_path, monkeypatch, {(n, 1): bad("数字が違う") for n in (1, 2, 3)})
    pipe._flag_check_ai_images(results, targets, keys=("g", "o"))
    assert [len(prompts) for prompts, _ in generated] == [2]


def test_one_image_never_stops_the_rest_but_a_dead_judge_does(tmp_path, monkeypatch):
    pipe = _pipe(tmp_path)
    monkeypatch.setattr(pipe, "REVIEW_PARALLEL", 1)
    items = [{"index": n} for n in range(1, 41)]
    asked, seen = [], []

    def flaky(t):
        asked.append(t["index"])
        if t["index"] % 2:
            raise RuntimeError("one bad answer")
        return {"ok": True}
    assert pipe._review_all(items, flaky, lambda t, v: seen.append(t["index"])) == 20 == len(seen)
    asked.clear()

    def dead(t):
        asked.append(t["index"])
        time.sleep(0.01)
        raise RuntimeError("down")
    assert pipe._review_all(items, dead, lambda t, v: None) == 0
    assert len(asked) < 15  # 全部を待たずに先へ進む


def test_stopping_the_job_ends_the_review_without_new_images(tmp_path, monkeypatch):
    import job_control
    extra = diagrams(*range(11, 31))
    pipe, results, targets, generated, seen = _setup_flag_check(
        tmp_path, monkeypatch, {(n, 1): bad("数字が違う") for n in range(1, 31)}, extra_targets=extra)
    real = verifier.verify_image

    def stop_after_the_third(*a, **kw):
        if len(seen) == 3:
            job_control.request(pipe.output_dir)
        time.sleep(0.01)
        return real(*a, **kw)
    monkeypatch.setattr(verifier, "verify_image", stop_after_the_third)
    try:
        pipe._verify_and_fix(results, targets, "g", "o")
        pipe._flag_check_ai_images(results, targets, keys=("g", "o"))
    finally:
        job_control.clear(pipe.output_dir)
    assert len(seen) < 12 and generated == []
    assert {row["status"] for row in pipe._rows_state.values()} == {"ok"}
    assert pipe._rows_state[1]["verify_status"] == "unverified"  # 見ていない絵を合格と言わない


def test_the_time_limit_covers_every_image(tmp_path):
    pipe = _pipe(tmp_path)
    measured, spare = 25, 2  # 1枚25秒でも、3並列で2倍以上の余裕
    for count in (15, 84, 180):
        budget = min(pipe.REVIEW_SECONDS_MAX, max(pipe.REVIEW_SECONDS_MIN, count * pipe.REVIEW_SECONDS_PER_IMAGE))
        assert budget >= count * measured / pipe.REVIEW_PARALLEL * spare


def test_a_resumed_run_reviews_reused_images_and_demoted_charts(tmp_path, monkeypatch):
    """run() を本当に通す。再開で使い回した絵（2・4）と、グラフにできず図解に回した絵（3）も見直す。"""
    import json
    import router
    job = tmp_path / "job"
    (job / "images").mkdir(parents=True)
    routes = {1: "illustration", 2: "diagram", 3: "chart", 4: "illustration"}
    rows = [{"no": n, "sentence": f"{n}つ目のテスト文章です。", "chapter_title": "第1章", "block_text": ""} for n in routes]
    save = lambda name, value: (job / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")  # noqa: E731
    (job / "manuscript.txt").write_text("て" * 200, encoding="utf-8")
    save("split_result.json", {"analysis": {"title": "再開"}, "chapters": [{"title": "第1章", "blocks": []}],
                               "rows": rows, "total_sentences": len(rows)})
    save("routes.json", {str(n): {"route": route, "reason": "r"} for n, route in routes.items()})
    save("prompts.json", {"rows": [{**r, "prompt": "p", "type": "diagram" if r["no"] == 3 else routes[r["no"]],
                                    "allowed_terms": []} for r in rows]})
    for n in (2, 4):
        _png(job / "images" / f"{n}.png")
    monkeypatch.setattr(plmod, "get_anthropic_client", lambda key="": type("C", (), {"with_options": lambda s, **k: s})())
    monkeypatch.setattr(router, "extract_chart_specs", lambda *a, **k: {})  # 数字を抜き出せない → 図解に回る
    drawn, seen = [], []

    def generate(**kw):
        drawn.append([p["index"] for p in kw["prompts"]])
        for p in kw["prompts"]:
            _png(Path(kw["output_dir"]) / f"{p['index']}.png")
        return [{"index": p["index"], "filename": f"{p['index']}.png", "success": True, "type": p["type"],
                 "prompt": "p", "error": ""} for p in kw["prompts"]]

    def verify(client, path, *a, **kw):
        seen.append(int(Path(path).stem))
        return {"ok": True, "verified": True, "reason": "", "style_ok": True, "style_score": 5}
    monkeypatch.setattr(plmod, "run_parallel_generation", generate)
    monkeypatch.setattr(verifier, "verify_image", verify)
    pipe = plmod.SentencePipeline(manuscript_text="て" * 200, output_dir=job, provider="nanobanana", gemini_key="dummy",
                                  verify_diagrams=True, web_image_count=0, route_mode="auto", resume=True,
                                  beat_mode=False, coverage_mode="scene", chart_engine="render")
    pipe.run()
    assert sorted(sum(drawn, [])) == [1, 3]  # 使い回した絵は作り直さない
    assert sorted(seen) == [1, 2, 3, 4]
    saved = {r["no"]: r["verify_status"] for r in json.loads((job / "rows_progress.json").read_text(encoding="utf-8"))["rows"]}
    assert saved == dict.fromkeys(routes, "pass")
