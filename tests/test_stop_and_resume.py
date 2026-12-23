"""途中で止めた一括生成を、続きから再開できる（2026-12-22 社長「直して本番に入れて」）。

以前は、止める合図が進み具合の通知の中で握りつぶされ、作り残しがあるのに完了扱いになって再開できなかった。
分解・判定・写真探し・画像生成・見直しは全部偽物で、run() と app の後始末は本物を通す。
"""
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app  # noqa: E402
import chart_restyle  # noqa: E402
import commons_searcher  # noqa: E402
import job_control  # noqa: E402
import pipeline as plmod  # noqa: E402
import quote_searcher  # noqa: E402
import renderer  # noqa: E402
import router  # noqa: E402
import verifier  # noqa: E402
import web_searcher  # noqa: E402
from test_style_check import _png  # noqa: E402

# 1 イラスト・2 図解・3 グラフ（描ける）・4 グラフ（数字が無く図解に回る）・5 写真（見つからず AI が描く）・6 写真（見つかる）
ROUTES = {1: "illustration", 2: "diagram", 3: "chart", 4: "chart", 5: "web_photo", 6: "web_photo"}
AI = [1, 2, 4, 5]


class Studio:
    """1回分の偽物。stop_at で名前の付いた瞬間に「止める」を押す。"""

    def __init__(self, tmp_path, monkeypatch):
        self.dir = tmp_path / "20261222_000000_stop01"
        (self.dir / "images").mkdir(parents=True)
        (self.dir / "job.json").write_text(json.dumps({"channel_id": "keizai", "status": "running"}), encoding="utf-8")
        self.calls, self.stop_at, self.bad = [], None, set()
        rows = [{"no": n, "sentence": f"{n}つ目のテスト文章です。", "chapter_title": "第1章", "block_text": ""} for n in ROUTES]
        client = type("C", (), {"with_options": lambda s, **k: s})()
        monkeypatch.setattr(app, "OUTPUT_DIR", tmp_path)
        for target, name, fake in (
            (plmod, "get_anthropic_client", lambda key="": client),
            (plmod, "split_manuscript", lambda *a, **k: self.at("split", {
                "analysis": {"title": "停止と再開"}, "chapters": [{"title": "第1章", "blocks": []}],
                "rows": [dict(r) for r in rows], "total_sentences": len(rows)})),
            (plmod, "route_all_sentences", lambda *a, **k: self.at("route", {
                n: {"route": route, "reason": "r", "search_query": "q", "topic": "t"} for n, route in ROUTES.items()})),
            (plmod, "generate_all_prompts", self.prompts), (plmod, "run_parallel_generation", self.generate),
            (router, "extract_chart_specs", lambda c, rs, **k: self.at("spec", {r["no"]: {"v": 1} for r in rs if r["no"] == 3})),
            (renderer, "render_chart", lambda spec, path, **k: self.at("chart", bool(_png(Path(path)) or True))),
            (commons_searcher, "run_commons_search_for_selections", self.search),
            (web_searcher, "download_thumbnail", lambda url, path: bool(_png(Path(path)) or True)),
            (verifier, "verify_image", self.verify),
        ):
            monkeypatch.setattr(target, name, fake)

    def at(self, name, value=None):
        self.calls.append(name)
        if name == self.stop_at:
            job_control.request(self.dir)
        return value

    def prompts(self, client, rows, **k):
        out = [{**r, "prompt": "p", "type": "illustration", "allowed_terms": []} for r in rows]
        return self.at("fallback_prompt" if [r["no"] for r in rows] == [5] else "prompt", out)

    def generate(self, **kw):
        out = []
        for p in kw["prompts"]:
            no = p["index"]
            if job_control.requested(self.dir):  # 本物の generator と同じ：まだ始めていない画像は作らない
                out.append({"index": no, "filename": None, "success": False, "error": "中止しました", "cancelled": True})
                continue
            kw["progress_callback"]({"index": no, "status": "generating"})
            _png(Path(kw["output_dir"]) / f"{no}.png")
            self.at(f"draw{no}")
            kw["progress_callback"]({"index": no, "status": "ok", "filename": f"{no}.png"})
            out.append({"index": no, "filename": f"{no}.png", "success": True, "type": p["type"], "prompt": "p", "error": ""})
        return out

    def search(self, client, selections, item_callback=None, should_stop=None, **k):
        self.at("search")
        for s in selections:
            if s["no"] == 6 and not should_stop():
                item_callback({"no": 6, "thumb_url": "https://example.org/6.jpg", "source_url": "https://example.org/6"})
        return {}

    def verify(self, client, path, *a, **k):
        no = int(Path(path).stem)
        self.at(f"review{no}")
        ok = no not in self.bad
        return {"ok": ok, "verified": True, "reason": "" if ok else "数字が違う", "fix_hint": "Fix.", "issue_tags": ["factual_risk"],
                "style_ok": True, "style_score": 5}

    def run(self, resume=False, stop_at=None, **options):
        self.calls, self.stop_at = [], stop_at
        settings = dict(verify_diagrams=True, photo_source="commons", web_image_count=2)
        self.pipe = plmod.SentencePipeline(
            manuscript_text="て" * 200, output_dir=self.dir, provider="nanobanana", gemini_key="dummy", route_mode="auto",
            beat_mode=False, coverage_mode="scene", chart_engine="render", resume=resume, **{**settings, **options})
        try:
            return self.pipe.run()
        finally:
            if job_control.requested(self.dir):
                app._finish_cancelled_job(self.dir, self.dir.name)
            job_control.clear(self.dir)  # app._run_pipeline_thread と同じ順

    def rows(self):
        return {r["no"]: r for r in json.loads((self.dir / "rows_progress.json").read_text(encoding="utf-8"))["rows"]}


@pytest.fixture
def studio(tmp_path, monkeypatch):
    s = Studio(tmp_path, monkeypatch)
    yield s
    job_control.clear(s.dir)


def test_the_title_is_kept_as_soon_as_it_is_known(studio, monkeypatch):
    """題を終わりにだけ入れていた時は、途中で止まった回が、どの原稿の回か分からなかった。"""
    titles = []
    with pytest.raises(job_control.JobCancelled):
        studio.run(stop_at="route", title_callback=titles.append)
    assert titles == ["停止と再開"]

    def broken(**options):
        options["title_callback"]("電気代の行方")
        raise RuntimeError("Error code: 503 - overloaded")
    monkeypatch.setattr(app, "SentencePipeline", broken)
    monkeypatch.setattr(app, "APP_PASSWORD", "")
    app._jobs.pop(studio.dir.name, None)
    args, error = app._build_resume_args(studio.dir.name)
    assert error is None
    app._run_pipeline_body(*args)
    state = json.loads((studio.dir / "job.json").read_text(encoding="utf-8"))
    assert (state["status"], state["title"]) == ("error", "電気代の行方")
    assert "電気代の行方" in app.app.test_client().get("/?legacy=1").get_data(as_text=True)
    app._jobs.pop(studio.dir.name, None)


@pytest.mark.parametrize("stage", ["split", "route", "spec", "chart", "prompt", "search", "draw1", "draw4", "review1",
                                   "review4", "fallback_prompt", "draw5", "review5"])
def test_stopping_anywhere_can_be_resumed_without_redoing_work(studio, stage):
    with pytest.raises(job_control.JobCancelled):
        studio.run(stop_at=stage)
    first = studio.calls
    assert not (studio.dir / "manifest.json").exists()
    assert "generating" not in {r["status"] for r in studio.rows().values()} if stage != "split" else True
    args, error = app._build_resume_args(studio.dir.name)
    assert error is None and args[18] is True
    settled = {no for no, r in studio.rows().items() if r.get("verify_status") == "pass"} if stage != "split" else set()

    manifest = studio.run(resume=True)
    drawn = [c for c in first + studio.calls if c.startswith("draw")]
    assert sorted(drawn) == [f"draw{n}" for n in AI]  # どの絵も1回だけ描く
    assert not {f"review{n}" for n in settled} & set(studio.calls)  # 合格した絵は見直さない
    rows = studio.rows()
    assert {n: rows[n]["verify_status"] for n in AI} == dict.fromkeys(AI, "pass")
    assert {r["status"] for r in rows.values()} == {"ok"}
    assert (rows[3]["engine"], rows[4]["engine"], rows[4]["route"]) == ("render", "ai", "diagram")
    assert rows[5]["route"] != "web_photo" and not rows[5].get("web_local_file")  # AI の絵を写真と言わない
    assert rows[6]["web_local_file"] == "6.jpg"
    assert manifest["generated"] == len(AI)


def test_the_single_automatic_redraw_is_not_repeated_after_a_resume(studio):
    studio.bad = {1, 2}  # 描き直しても直らない
    with pytest.raises(job_control.JobCancelled):
        studio.run(stop_at="fallback_prompt")
    assert studio.calls.count("draw1") == studio.calls.count("draw2") == 2
    studio.run(resume=True)
    assert not {"draw1", "draw2", "review1", "review2"} & set(studio.calls)
    assert studio.rows()[2]["verify_reason"] == "1回描き直しても残った点: 数字が違う"


def test_a_photo_search_left_behind_cannot_touch_the_resumed_job(studio, monkeypatch):
    found, release = threading.Event(), threading.Event()

    def slow(client, selections, item_callback=None, **k):
        release.wait(10)
        item_callback({"no": 6, "thumb_url": "https://example.org/late.jpg", "source_url": "https://example.org/late"})
        found.set()
        return {}
    monkeypatch.setattr(commons_searcher, "run_commons_search_for_selections", slow)
    started = time.monotonic()
    with pytest.raises(job_control.JobCancelled):
        studio.run(stop_at="review4")
    assert time.monotonic() - started < 5  # 写真探しの完了（最大5分）を待たずに止まる
    before = (studio.dir / "rows_progress.json").read_bytes()
    release.set()
    assert found.wait(5)
    time.sleep(0.2)
    assert (studio.dir / "rows_progress.json").read_bytes() == before
    assert not (studio.dir / "images" / "6.jpg").exists() and not (studio.dir / "web_results.json").exists()


def test_chart_restyling_continues_within_the_original_limit(studio, monkeypatch):
    routes = {n: {"route": "chart", "reason": "r"} for n in ROUTES}
    monkeypatch.setattr(plmod, "route_all_sentences", lambda *a, **k: routes)
    monkeypatch.setattr(router, "extract_chart_specs", lambda c, rs, **k: {r["no"]: {"v": r["no"]} for r in rs})
    monkeypatch.setattr(chart_restyle, "CHART_RESTYLE_MAX", 4)

    def restyle(images, no, **k):
        studio.at(f"restyle{no}")
        return {"restyled": True, "variants": ["plain", "screen"], "variant": "screen"}
    monkeypatch.setattr(chart_restyle, "restyle_chart_file", restyle)
    options = dict(chart_ai_restyle=True, openai_key="dummy")
    with pytest.raises(job_control.JobCancelled):
        studio.run(stop_at="restyle2", **options)
    assert [c for c in studio.calls if c.startswith("restyle")] == ["restyle1", "restyle2"]
    studio.run(resume=True, **options)
    assert [c for c in studio.calls if c.startswith("restyle")] == ["restyle3", "restyle4"]  # 上限4枚は前回の分も数える
    rows = studio.rows()
    assert rows[1]["chart_variant"] == "screen" and rows[1]["chart_spec"] == {"v": 1}  # 前回の版の記録も残る


def test_realistic_images_drawn_instead_of_photos_are_reviewed_too(studio):
    studio.run(allow_ai_realphoto=True)
    row = studio.rows()[5]
    assert row["route"] == "realphoto" and row["verify_status"] == "pass"


@pytest.mark.parametrize("finished", [True, False])
def test_the_job_is_called_stopped_only_when_something_is_left(studio, monkeypatch, finished):
    """app の後始末：全部できていれば「完了」、途中なら「停止済み」（枚数つき）。"""
    monkeypatch.setattr(app, "_notify_job_done", lambda *a, **k: None, raising=False)
    (studio.dir / "manuscript.txt").write_text("て" * 200, encoding="utf-8")
    args, error = app._build_resume_args(studio.dir.name)
    assert error is None

    def run(pipe):
        job_control.request(studio.dir)
        if not finished:
            _png(studio.dir / "images" / "1.png")
            plmod.save_json(studio.dir / "rows_progress.json", {"rows": [
                {"no": 1, "display": "image", "status": "generating", "filename": "1.png"},
                {"no": 2, "display": "image", "status": "pending", "filename": None}]})
            raise job_control.JobCancelled()
        return {"title": "t", "generated": 2, "failed": 0, "total_sentences": 2}
    monkeypatch.setattr(plmod.SentencePipeline, "run", run)
    app._run_pipeline_body(*args)
    state = json.loads((studio.dir / "job.json").read_text(encoding="utf-8"))
    assert state["status"] == ("completed" if finished else "cancelled")
    assert (state["generated"], state["total_sentences"]) == ((2, 2) if finished else (1, 2))
    if not finished:
        assert [r["status"] for r in studio.rows().values()] == ["ok", "failed"]  # 元の絵がある方は使える


def test_photo_searches_end_early_when_told_to_stop(monkeypatch):
    asked = []
    stop = lambda: len(asked) >= 2  # noqa: E731
    selections = [{"no": n, "query": "q", "topic": "t", "sentence": "s"} for n in range(12)]
    monkeypatch.setattr(commons_searcher, "search_commons_candidates", lambda *a, **k: asked.append(1) or [])
    monkeypatch.setattr(commons_searcher, "_translate_queries", lambda *a: pytest.fail("止めた後に英訳しない"))
    commons_searcher.run_commons_search_for_selections(object(), selections, max_workers=1, should_stop=stop)
    assert len(asked) == 2
    asked.clear()
    monkeypatch.setattr(quote_searcher, "find_quote_photo", lambda *a, **k: asked.append(1) or {})
    quote_searcher.run_quote_search_for_selections(object(), selections, max_workers=1, should_stop=stop)
    assert len(asked) == 2
    asked.clear()
    monkeypatch.setattr(web_searcher, "search_single_sentence", lambda *a: asked.append(1) or time.sleep(0.02) or {"no": 1})
    web_searcher.run_web_search_for_selections(object(), selections, max_workers=1, should_stop=stop)
    assert len(asked) < 6
