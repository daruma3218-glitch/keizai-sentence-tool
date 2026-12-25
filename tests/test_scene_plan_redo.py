"""描く前の設計（scene_plan）のある場面を、人が作り直した時（2026-12-24）。

人が直した言葉・替えた種類・頼んだことが、絵の決まりと、その次の「候補を生成」に伝わるか。画像と文章の AI は代役。
"""
import json
import re

import pytest
from PIL import Image

import app
import commons_searcher
import generator
import image_memory
import material_routes
import material_store as store
import pipeline as plmod
import prompter
import quote_searcher
import scene_plan
import verifier
from test_scene_plan import CHANNELS, ROOT, WORLD
from test_stop_and_resume import Studio

TOKEN = {"X-Material-CSRF": "offline-token"}


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(commons_searcher, "WIKIMEDIA_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(image_memory, "release_unused_memory", lambda: None)
    monkeypatch.setenv("MATERIAL_AUTO_REVIEW", "off")
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    monkeypatch.setattr(app, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(app, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(app, "APP_PASSWORD", "test-password")
    app.OUTPUT_DIR.mkdir()
    app.app.config.update(TESTING=True)
    material_routes.ACTIVE.clear()
    client = app.app.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True, material_csrf="offline-token")
    return client, tmp_path


@pytest.fixture
def sent(monkeypatch):
    """画像AIへ渡す全文と、見本の数を、送る直前で受け取る。"""
    calls = []
    real = generator.ParallelImageGenerator._generate_one

    async def spy(self, entry, output_dir, semaphore):
        calls.append({"entry": dict(entry)})
        return await real(self, entry, output_dir, semaphore)

    def draw(self, full_prompt, output_path, use_reference=False, ref=None, mime=None, **kw):
        calls[-1].update(full=full_prompt, refs=len(ref) if isinstance(ref, list) else int(bool(ref or use_reference)))
        Image.new("RGB", (1536, 864), (len(calls) * 37 % 255, 80, 160)).save(output_path)
        return True, ""
    monkeypatch.setattr(generator.ParallelImageGenerator, "_generate_one", spy)
    monkeypatch.setattr(generator.ParallelImageGenerator, "_dispatch_sync_generate", draw)
    return calls


def ai_answers(monkeypatch, **answer):
    asked = []

    def fake(client, query, system, **kw):
        asked.append("".join(c["text"] for c in query) if isinstance(query, list) else str(query))
        return json.dumps([{"no": 1, "point": "値上げに困る", "same_as": None, "parts": ["母親"], "image_text": [], "character": False, **answer}],
                          ensure_ascii=False)
    monkeypatch.setattr(prompter, "claude_query", fake)
    return asked


def scene(**more):
    texts = ["税率8%なら 1万円", "税率1%なら 9,352円"]
    return {"no": 1, "chapter_index": 1, "block_index": 0, "chapter_title": "第1章", "sentence": "税率が1%になると、9,352円になります。",
            "block_text": "税率が1%になると、9,352円になります。", "route": "diagram", "type": "diagram", "engine": "ai", "status": "ok",
            "display": "image", "filename": "1.png", "character": False,
            "prompt": "Two price cards side by side. Left card 「税率8%なら 1万円」, right card 「税率1%なら 9,352円」.", "allowed_terms": texts,
            "diagram_blueprint": {"plan": 1, "point": "税率が下がると安くなる", "form": "versus", "same_as": None, "parts": ["左の札", "右の札"],
                                  "labels": texts}, **more}


def job(root, row, **job_state):
    d = root / "output" / "sample"
    (d / "images").mkdir(parents=True)
    store.bind_job(root, d, store.create_project(root, "economy", "試験用の原稿", dict(CHANNELS["keizai"]["defaults"])))
    store.save(d / "job.json", {"status": "completed", "channel_id": "keizai", "worldview_desc": WORLD, "style_lock": True, **job_state})
    store.save(d / "manifest.json", {"channel_id": "keizai", "title": "消費税", "worldview_desc": WORLD, "style_lock": True,
                                     "provider": "gpt-image", "style_preset": "flat_infographic", **job_state})
    if row.get("filename"):
        Image.new("RGB", (1536, 864), "blue").save(d / "images" / row["filename"])
    store.save(d / "rows_progress.json", {"rows": [row]})
    store.save(d / "prompts.json", {"rows": [dict(row)]})
    library = store.load_library(d)
    store.sync_originals(d, library)
    store.commit_library(d, library, "sync")
    return d


def redo(client, **data):
    answer = client.post("/api/regenerate/sample/1", data=data)
    assert answer.status_code == 200, answer.text


def another(client, d, sent, **data):
    sent.clear()
    answer = client.post("/api/material-jobs/sample/variant", headers=TOKEN, data={
        "request_id": "again", "kind": "generate", "no": "1", "revision": store.load_library(d)["revision"], **data})
    assert answer.status_code == 200, answer.text
    return sent[-1]


def saved(d):
    return store.read(d / "rows_progress.json")["rows"][0]


def test_edited_words_reach_the_picture_and_the_next_version(studio, sent):
    client, root = studio
    d = job(root, scene())
    redo(client, diagram_edit="1", diagram_labels="いま 1万円\r\n税率1%なら 9,352円", diagram_structure="comparison")
    words = ["いま 1万円", "税率1%なら 9,352円"]  # 「9,352円」は割れない
    assert sent[-1]["entry"]["allowed_terms"] == saved(d)["allowed_terms"] == saved(d)["diagram_blueprint"]["labels"] == words
    assert "Left card 「いま 1万円」" in sent[-1]["full"] and "税率8%なら" not in sent[-1]["full"]
    assert "「いま 1万円」" in another(client, d, sent)["full"] and "税率8%なら" not in sent[-1]["full"]


def test_adding_a_word_keeps_the_word_edited_at_the_same_time(studio, sent):
    client, root = studio
    d = job(root, scene())
    words = ["いま 1万円", "税率1%なら 9,352円", "あれ、648円も安い"]  # 台本のセリフの「、」でも割れない
    redo(client, diagram_edit="1", diagram_labels="\n".join(words), diagram_structure="comparison")
    assert "Left card 「いま 1万円」" in sent[-1]["full"] and scene_plan.NO_LETTERS not in saved(d)["prompt"]
    assert saved(d)["allowed_terms"] == words


def test_an_empty_list_of_words_means_a_picture_without_words(studio, sent):
    client, root = studio
    d = job(root, scene())
    redo(client, diagram_edit="1", diagram_labels="", diagram_structure="comparison")
    assert saved(d)["allowed_terms"] == saved(d)["diagram_blueprint"]["labels"] == sent[-1]["entry"]["allowed_terms"] == []
    assert saved(d)["prompt"].count(scene_plan.NO_LETTERS) == 2 and "税率8%なら" not in sent[-1]["full"]


@pytest.mark.parametrize("before, after, made", [
    ("ABC", ["A2", "B", "C"], "A2 B C -"), ("ABC", ["A2", "B", "C", "D"], "A2 B C D"), ("ABC", ["A", "B2", "C2", "D"], "A B2 C2 D"),
    ("ABC", ["B", "C"], "- B C -"), ("ABC", ["A2", "C"], "A2 - C -"), ("ABC", ["C", "B", "A"], "A B C -"), ("ABC", [], "- - - -"),
])
def test_edited_words_go_to_the_place_of_the_words_before(before, after, made):
    prompt = " ".join(f"「{t}」" for t in before) + " " + scene_plan.NO_LETTERS  # 最後は、台本に無い数字を外した所
    assert scene_plan.with_texts(prompt, list(before), after).replace(scene_plan.NO_LETTERS, "-").replace("「", "").replace("」", "") == made


def test_words_on_one_line_are_still_split_for_scenes_without_a_plan(studio, sent):
    client, root = studio
    job(root, scene(diagram_blueprint={}, allowed_terms=[]))
    redo(client, diagram_edit="1", diagram_labels="税率、値段, 差額\n9,352円")
    assert sent[-1]["entry"]["allowed_terms"] == ["税率", "値段", "差額", "9,352円"]


@pytest.mark.parametrize("to", ["realphoto", "illustration"])
def test_the_next_version_follows_the_kind_a_person_chose(studio, sent, monkeypatch, to):
    client, root = studio
    d = job(root, scene())
    ai_answers(monkeypatch, form="person", type=to, prompt="A shopper choosing vegetables in a supermarket.")
    redo(client, force_route=to)
    assert (saved(d)["route"], saved(d)["type"]) == (to, to) and "price cards" not in saved(d)["prompt"]
    made = another(client, d, sent)
    assert made["entry"]["type"] == to and "price cards" not in made["full"] and "税率8%なら" not in made["full"]


def test_a_simple_prompt_is_redrawn_the_way_the_plan_chose(studio, sent, monkeypatch):
    client, root = studio
    d = job(root, scene(filename="", status="failed", prompt="Simple automatic prompt.", allowed_terms=[], diagram_blueprint={}, prompt_fallback=True))
    ai_answers(monkeypatch, form="person", type="illustration", prompt="A mother sighs in a supermarket aisle.")
    redo(client)
    assert sent[-1]["entry"]["type"] == "illustration" and "EXPLANATION BOARD" not in sent[-1]["full"]
    assert (saved(d)["route"], saved(d)["type"]) == ("illustration",) * 2 and scene_plan.is_planned(saved(d))
    assert "A mother sighs" in another(client, d, sent)["full"]


def test_a_request_beats_the_list_of_words(studio, sent):
    client, root = studio
    job(root, scene())
    redo(client, extra_instruction="「税率8%なら 1万円」の札を消してください")
    full = sent[-1]["full"]
    assert "Editor request (highest priority" in full and 'unless an "Editor request" removes or changes one' in full
    assert "Additional instruction" not in full


def test_a_simple_prompt_does_not_keep_the_plan_of_the_kind_before(studio, sent, monkeypatch):
    client, root = studio
    d = job(root, scene())
    monkeypatch.setattr(prompter, "generate_all_prompts", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no answer")))
    redo(client, force_route="illustration")
    assert sent[-1]["entry"]["diagram_blueprint"] == {} and not scene_plan.is_planned(saved(d))


@pytest.mark.parametrize("now", ["web_photo", "chart", "skip"])
def test_another_version_of_a_scene_changed_to_a_photo_or_chart_forgets_the_plan(studio, sent, now):
    client, root = studio
    made = another(client, job(root, scene(route=now)), sent)
    assert made["entry"]["diagram_blueprint"] == {} and "price cards" not in made["full"]


def test_the_plan_of_other_channels_is_passed_as_before(studio, sent):
    client, root = studio
    plan = {"structure": "comparison", "visual_goal": "税率の差"}
    assert another(client, job(root, scene(diagram_blueprint=plan)), sent)["entry"]["diagram_blueprint"] == plan


@pytest.mark.parametrize("ask", ["先生は描かない。買い物客の女性にしてください", "〇〇先生削除", "先生を消して", "先生を店員に変えて"])
def test_no_professor_means_no_professor(studio, sent, ask):
    client, root = studio
    d = job(root, scene(route="illustration", type="illustration", character=True, allowed_terms=[],
                        prompt="The professor stands on the left and points at a price card."))

    def gone(made):
        return "the EXACT recurring character" not in made["full"] and "The professor stands" not in made["full"]
    assert gone(another(client, d, sent, instruction=ask))
    assert not gone(another(client, d, sent, instruction="もっと大きく", request_id="big"))
    redo(client, extra_instruction=ask)
    assert gone(sent[-1]) and sent[-1]["refs"] == 1 and "STYLE REFERENCE" not in sent[-1]["full"]  # 元の絵だけを渡す（先生の見本は渡さない）
    assert not saved(d)["character"] and gone(another(client, d, sent, request_id="next"))  # 次の候補でも戻らない


@pytest.mark.parametrize("ask, gone", [
    ("先生なしで", True), ("先生の絵は不要です", True), ("先生（左）を消して", True), ("先生は必要ないです", True), ("先生は描かなくていい", True),
    ("先生のいない構図で", True), ("先生と吹き出しを消して", True), ("先生ではなく一般の女性に", True), ("人物なし", True),
    ("先生は削除しないで", False), ("先生を消さないで", False), ("先生なしだと寂しいので入れてください", False), ("先生の後ろの棚を消して", False),
    ("先生が消しゴムを持っている絵", False), ("先生を除いて全部消して", False), ("先生以外を消して", False), ("先生を右の人に向けて", False),
    ("通行人を消して", False), ("もっと大きく", False),
])
def test_only_a_request_to_remove_him_removes_the_professor(ask, gone):
    prompt, request, answer = scene_plan.without_professor("The professor points at a card.", ask)
    assert answer == gone and ("The professor points" in prompt) != gone and (gone or request == ask)


def test_the_goal_written_in_the_plan_does_not_remove_the_professor(studio, sent):
    client, root = studio
    job(root, scene(prompt="The professor points at a card 「税率8%なら 1万円」."))
    redo(client, diagram_edit="1", diagram_labels="税率8%なら 1万円", diagram_visual_goal="先生は不要な支出を指さす")
    assert "The professor points" in sent[-1]["full"] and sent[-1]["refs"] > 1


def test_the_diagram_mode_is_not_changed(studio, sent, monkeypatch):
    import channel_diagrams
    assert channel_diagrams.limits(CHANNELS["keizai"]["defaults"]) == (150, 50)
    client, root = studio
    job(root, scene(diagram_blueprint={}), diagram_options={"mode": "key"})
    asked = ai_answers(monkeypatch, form="person", type="illustration", prompt="A shopper.")
    redo(client, force_route="illustration")
    assert asked and not any("【台本】" in text for text in asked)  # 選んだ要所の文だけを、続きの台本として読ませない


@pytest.mark.parametrize("broken", [False, True])
def test_a_stand_in_for_a_missing_photo_keeps_the_plan(tmp_path, monkeypatch, broken):
    kinds = {n: "web_photo" if n in (3, 4) else "illustration" for n in range(1, 25)}
    s = Studio(tmp_path, monkeypatch)
    monkeypatch.setattr(plmod, "split_manuscript", lambda *a, **k: {
        "analysis": {"title": "写真が無い"}, "chapters": [{"title": "第1章", "blocks": []}], "total_sentences": len(kinds),
        "rows": [{"no": n, "sentence": f"{n}つ目の店が値上げをしました。", "chapter_title": "第1章", "chapter_index": 1, "block_index": n,
                  "block_text": f"段落{n}"} for n in kinds]})
    monkeypatch.setattr(plmod, "route_all_sentences", lambda *a, **k: {
        n: {"route": r, "reason": "r", "search_query": "q", "topic": "t", "importance": 5, "beat": "new"} for n, r in kinds.items()})
    for module, name in ((commons_searcher, "run_commons_search_for_selections"), (quote_searcher, "run_quote_search_for_selections"),
                         (commons_searcher, "suggest_query")):
        monkeypatch.setattr(module, name, lambda *a, **k: {})
    monkeypatch.setattr(plmod, "generate_all_prompts", prompter.generate_all_prompts)

    def reply(client, query, system, **kw):
        text = "".join(c["text"] for c in query) if isinstance(query, list) else query
        return json.dumps([{"no": int(n), "point": "値上げ", "form": "versus" if n == "3" else "person", "same_as": None, "parts": ["店主"],
                            "image_text": ["値上げ"], "type": "illustration", "character": False, "prompt": f"Scene {n}: a price tag 「値上げ」."}
                           for n in dict.fromkeys(re.findall(r"★(\d+)：", text))], ensure_ascii=False)
    monkeypatch.setattr(prompter, "claude_query", reply)
    drawn, real = {}, s.generate

    def generate(**kw):
        drawn.update({p["index"]: dict(p) for p in kw["prompts"]})
        return real(**kw)
    monkeypatch.setattr(plmod, "run_parallel_generation", generate)
    seen = []

    def look(client, path, sentence, img_type="diagram", **kw):
        no = int(re.match(r"(\d+)", path.stem).group(1))
        seen.append((no, img_type, bool((kw.get("diagram_blueprint") or {}).get("plan"))))
        off_style = no == 4 and sum(n == 4 for n, *_ in seen) == 1  # 1回目だけ画風が外れている
        return {"ok": True, "verified": True, "reason": "", "fix_hint": "", "issue_tags": [], "style_ok": not off_style,
                "style_score": 1 if off_style else 5, "style_issue": "写真風" if off_style else ""}
    monkeypatch.setattr(verifier, "verify_image", look)
    if broken:  # 代わりに描いた図の見直しだけが止まっても、イラストは見る
        check = plmod.SentencePipeline._verify_and_fix

        def stops(self, made, targets, *a, **kw):
            if {t["index"] for t in targets} <= {3, 4}:
                raise RuntimeError("offline")
            return check(self, made, targets, *a, **kw)
        monkeypatch.setattr(plmod.SentencePipeline, "_verify_and_fix", stops)
    plmod.SentencePipeline(
        manuscript_text="て" * 200, output_dir=s.dir, provider="gpt-image", openai_key="dummy", route_mode="auto", beat_mode=True,
        coverage_mode="scene", chart_engine="ai", worldview_desc=WORLD, style_lock=True, channel_id="keizai", allow_ai_realphoto=False,
        photo_source="commons_then_quote", web_image_count=30, max_diagrams=300, verify_diagrams=True, style_check=True,
        character_ref_path=str(ROOT / CHANNELS["keizai"]["defaults"]["character_ref"])).run()
    rows = s.rows()
    assert [x for x in seen if x[0] in (3, 4)] == [(3, "diagram", True)][broken:] + [(4, "illustration", True), (4, "illustration", True)]
    assert rows[4]["style_fixed"] and {n for n, *_ in seen} == set(kinds) - ({3} if broken else set())
    assert [(drawn[n]["type"], rows[n]["type"], rows[n]["route"]) for n in (3, 4)] == [("diagram",) * 3, ("illustration",) * 3]
    assert all(scene_plan.is_planned(drawn[n]) and scene_plan.is_planned(rows[n]) for n in (1, 3, 4))


# ---- 途中で止めて再開した時 ----
def _card(no, count):
    return {"chart_type": "bar" if count > 1 else "big_number", "title": "値段", "unit": "円",
            "series": [{"label": f"店{i}", "value": i + 1} for i in range(count)]}


@pytest.mark.parametrize("answered", [True, False])
def test_a_planned_number_card_does_not_turn_into_a_chart_on_resume(tmp_path, monkeypatch, answered):
    """再開で数字を抜き出し直すと、答えが変わった札だけがグラフになり、前の設計と比べた見直しで上書きされていた。"""
    import job_control
    import renderer
    import router
    s = Studio(tmp_path, monkeypatch)
    kinds = {1: "illustration", 2: "chart", 3: "chart", 4: "illustration"}
    monkeypatch.setattr(plmod, "split_manuscript", lambda *a, **k: {
        "analysis": {"title": "値段"}, "chapters": [{"title": "第1章", "blocks": []}], "total_sentences": len(kinds),
        "rows": [{"no": n, "sentence": f"{n}つ目の値段は{n}円です。", "chapter_title": "第1章", "chapter_index": 1, "block_index": n,
                  "block_text": f"{n}つ目の値段は{n}円です。"} for n in kinds]})
    monkeypatch.setattr(plmod, "route_all_sentences", lambda *a, **k: {
        n: {"route": r, "reason": "r", "importance": 5, "beat": "new"} for n, r in kinds.items()})
    asked, counts, silent = [], {2: 1, 3: 3}, set() if answered else {"2"}  # 設計の答えが無く、簡易の指示文になった札も同じ
    monkeypatch.setattr(router, "extract_chart_specs", lambda client, rows, **k: (
        asked.append([r["no"] for r in rows]), {r["no"]: _card(r["no"], counts[r["no"]]) for r in rows})[1])
    monkeypatch.setattr(renderer, "render_chart", lambda spec, path, **k: (Image.new("RGB", (64, 36), "white").save(path), True)[1])
    monkeypatch.setattr(plmod, "generate_all_prompts", prompter.generate_all_prompts)
    monkeypatch.setattr(prompter, "claude_query", lambda client, query, system, **kw: json.dumps([
        {"no": int(n), "point": "値段", "form": "number", "same_as": None, "parts": ["数字"], "image_text": [f"{n}円"], "type": "diagram",
         "character": False, "prompt": f"One huge number 「{n}円」."}
        for n in dict.fromkeys(re.findall(r"★(\d+)：", "".join(c["text"] for c in query))) if n not in silent], ensure_ascii=False))
    real = s.generate

    def stop_midway(**kw):
        job_control.request(s.dir)
        return [{"index": p["index"], "filename": None, "success": False, "error": "中止しました", "cancelled": True} for p in kw["prompts"]]

    def run(resume, draw):
        monkeypatch.setattr(plmod, "run_parallel_generation", draw)
        plmod.SentencePipeline(
            manuscript_text="て" * 200, output_dir=s.dir, provider="gpt-image", openai_key="dummy", route_mode="auto", beat_mode=True,
            coverage_mode="scene", chart_engine="render", worldview_desc=WORLD, style_lock=True, channel_id="keizai", max_diagrams=300,
            verify_diagrams=False, resume=resume).run()

    with pytest.raises(job_control.JobCancelled):
        run(False, stop_midway)
    job_control.clear(s.dir)
    assert asked == [[2, 3]] and s.rows()[2]["engine"] == "ai"
    counts[2] = 5  # 再開した時の答えが変わっても
    silent.clear()
    run(True, real)
    assert asked == [[2, 3]]  # 決めた札は、聞き直さない
    assert (s.rows()[2]["engine"], s.rows()[2]["type"], s.rows()[3]["engine"]) == ("ai", "diagram", "render")
    assert scene_plan.is_planned(s.rows()[2])
