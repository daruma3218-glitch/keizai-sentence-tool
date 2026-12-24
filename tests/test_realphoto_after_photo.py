"""実写が合う場面は、本物の写真を先に探し、見つからない時だけ AI の実写風にする（2026-12-24・日本カラクリ経済学）。

社長 12/24「全部おすすめで」（いい写真が無い時だけ、AIの実写風の絵を作れる設定に変える。学び直しTVは変えない）。
分解・判定・写真探し・画像生成・見直しは全部偽物で、pipeline.run() は本物を通す。
"""
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app  # noqa: E402
import commons_searcher  # noqa: E402
import limb_qa  # noqa: E402
import pipeline as plmod  # noqa: E402
import quote_searcher  # noqa: E402
import verifier  # noqa: E402
from generator import STAND_IN_PHOTO_RULE  # noqa: E402
from test_resume_keeps_work_20261224 import _client, studio as by_hand  # noqa: E402,F401
from test_stop_and_resume import studio  # noqa: E402,F401

ON = dict(allow_ai_realphoto=True, realphoto_after_photo=True)


def pipe(tmp_path, **options):
    return plmod.SentencePipeline(manuscript_text="て" * 200, output_dir=tmp_path / "job", channel_id="keizai",
                                  **{**ON, "web_image_count": 30, "max_diagrams": 150, **options})


def entry(route, importance=3):
    return {"route": route, "reason": "r", "search_query": "", "topic": "", "importance": importance}


def kinds(routes):
    return {no: rt["route"] for no, rt in routes.items()}


def test_only_karakuri_looks_for_a_photo_first():
    settings = {c["id"]: c["defaults"] for c in json.loads((app.PROJECT_ROOT / "channels.json").read_text(encoding="utf-8"))["channels"]}
    karakuri = settings.pop("keizai")
    assert karakuri["allow_ai_realphoto"] is True and karakuri["realphoto_after_photo"] is True
    assert karakuri["realphoto_watermark"] is True  # 右上の「イメージ」
    assert settings["otona"]["allow_ai_realphoto"] is False  # 大人の学び直しTVは変えない
    assert not any("realphoto_after_photo" in d for d in settings.values())


def test_a_full_episode_keeps_illustrations_in_the_lead(tmp_path):
    """本番の1本（265文・写真11・実写風が合う39）と同じ数で、写真と実写風は合わせて画像150枚の2割まで。"""
    routes = {n: entry("illustration") for n in range(1, 266)}
    for n in range(5, 265, 24):
        routes[n] = entry("web_photo")
    scenes = [n for n in range(3, 266, 6) if routes[n]["route"] == "illustration"][:39]
    for n in scenes:
        routes[n] = entry("realphoto", 5 if n in scenes[-3:] else 3)
    photos = sum(k == "web_photo" for k in kinds(routes).values())
    assert (photos, len(scenes)) == (11, 39)
    turned = pipe(tmp_path)._apply_realphoto_policy(routes)
    tried = sorted(n for n, rt in routes.items() if rt.get("ai_photo"))
    assert len(tried) == 30 - photos and turned == len(scenes) - len(tried)
    assert "realphoto" not in kinds(routes).values()  # 写真を探さずに実写風を作る場面は無い
    assert set(scenes[-3:]) <= set(tried)  # 重要な場面から
    assert min(tried) < 60 and any(90 < n < 180 for n in tried)  # 残りは動画の前の方に固めない
    assert all(kinds(routes)[n] == "illustration" for n in scenes if n not in tried)


@pytest.mark.parametrize("options", [dict(auto_web_photos=False), dict(web_image_count=0), dict(max_diagrams=1)])
def test_without_a_photo_search_the_scenes_stay_illustrations(tmp_path, options):
    routes = {1: entry("realphoto"), 2: entry("web_photo"), 3: entry("diagram")}
    pipe(tmp_path, **options)._apply_realphoto_policy(routes)
    assert kinds(routes) == {1: "illustration", 2: "web_photo", 3: "diagram"}


def test_the_ban_on_realistic_images_wins(tmp_path):
    """前に作った案件（実写風を作らない設定）は、これまでどおり。"""
    routes = {1: entry("realphoto")}
    banned = pipe(tmp_path, allow_ai_realphoto=False)
    assert banned.realphoto_after_photo is False
    assert banned._apply_realphoto_policy(routes) == 1 and "AI実写風なし" in routes[1]["reason"]
    assert banned._realphoto_fallback_route({"ai_photo": True}) == "illustration"


@pytest.fixture
def episode(studio, monkeypatch):  # noqa: F811
    """7 と 8 は実写が合う場面（8 だけ写真がある）。5 は特定の人物で、写真が無い。"""
    plan = {1: "illustration", 2: "diagram", 5: "web_photo", 6: "web_photo", 7: "realphoto", 8: "realphoto"}
    plan |= {n: "illustration" for n in range(9, 23)}
    monkeypatch.setattr(plmod, "split_manuscript", lambda *a, **k: {
        "analysis": {"title": "写真が先"}, "chapters": [{"title": "第1章", "blocks": []}], "total_sentences": len(plan),
        "rows": [{"no": n, "sentence": f"{n}つ目のテスト文章です。", "chapter_title": "第1章", "block_text": f"段落{n}"} for n in plan]})
    monkeypatch.setattr(plmod, "route_all_sentences", lambda *a, **k: {
        n: dict(entry(route, 5 if route == "realphoto" else 3), search_query="q", topic="t") for n, route in plan.items()})
    studio.words, studio.asked, studio.quoted, studio.checked = [], {}, [], {}

    def words(client, sentence, context="", scene=False):
        assert scene
        studio.words.append((sentence, context))
        return {"query": "coffee shop interior", "topic": "喫茶店の店内"} if sentence.startswith("7") else {}

    def search(client, selections, item_callback=None, **k):
        studio.asked = {s["no"]: (s["query"], s["topic"]) for s in selections}
        found = {}
        for s in selections:
            if s["no"] in (6, 8):
                found[s["no"]] = {"no": s["no"], "thumb_url": f"https://example.org/{s['no']}.jpg", "source_url": f"https://example.org/{s['no']}"}
                item_callback(found[s["no"]])
        return found
    monkeypatch.setattr(commons_searcher, "suggest_query", words)
    monkeypatch.setattr(commons_searcher, "run_commons_search_for_selections", search)
    monkeypatch.setattr(quote_searcher, "run_quote_search_for_selections",
                        lambda client, selections, **k: studio.quoted.extend(s["no"] for s in selections))
    check = verifier.verify_image
    monkeypatch.setattr(verifier, "verify_image", lambda client, path, excerpt, kind, **k: (
        studio.checked.__setitem__(int(Path(path).stem), (kind, k.get("allowed_terms"))) or check(client, path)))
    studio.options = dict(ON, photo_source="commons_then_quote", web_image_count=30, realphoto_watermark=True)
    return studio


def test_a_realistic_image_is_drawn_only_when_no_photo_was_found(episode):
    episode.run(**episode.options)
    rows = episode.rows()
    assert {n: rows[n]["route"] for n in (5, 6, 7, 8)} == {5: "illustration", 6: "web_photo", 7: "realphoto", 8: "web_photo"}
    assert rows[7]["type"] == "realphoto" and rows[7]["prompt"].endswith(STAND_IN_PHOTO_RULE) and rows[7]["web_fallback"]
    assert STAND_IN_PHOTO_RULE not in rows[5]["prompt"]  # 特定の人物・出来事は、実写風で作らない
    assert rows[8]["filename"] == "8.jpg" and not rows[8].get("web_fallback")
    # 探す物は、文と前後の段落から決める。決められない時は文のまま探す
    assert sorted(episode.words) == [("7つ目のテスト文章です。", "段落7"), ("8つ目のテスト文章です。", "段落8")]
    assert episode.asked[7] == ("coffee shop interior", "喫茶店の店内") and episode.asked[8][0].startswith("8つ目")
    assert rows[7]["web_query"] == "coffee shop interior"
    assert episode.quoted == [5]  # 特定の物でなくてよい場面は、引用で他社の写真を借りない
    assert episode.checked[7] == ("realphoto", ["イメージ"])  # 入れた印を、余計な文字と見ない
    manifest = json.loads((episode.dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["allow_ai_realphoto"] is True and manifest["realphoto_after_photo"] is True


def test_the_choice_is_kept_when_the_run_is_resumed(episode):
    episode.run(**episode.options)
    before = episode.rows()
    episode.run(resume=True, **episode.options)
    assert not [c for c in episode.calls if c.startswith("draw")]
    after = episode.rows()
    assert {n: (r["route"], r["filename"]) for n, r in after.items()} == {n: (r["route"], r["filename"]) for n, r in before.items()}
    assert "AI実写風" in after[7]["route_reason"] and "イラスト" in after[5]["route_reason"]


def photo(name):
    return {"title": f"{name}.jpg", "thumb_url": f"https://example.org/{name}.jpg", "url": "", "license": "CC0", "license_url": "",
            "attribution": "", "commons_page_url": f"https://example.org/File:{name}"}


def test_an_ordinary_scene_does_not_borrow_a_particular_shop_or_event(monkeypatch):
    """12/24 の試しで、震災の品切れの棚と、特定のスーパーの売り場が、値段の話の場面に選ばれた。"""
    asked = []
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **k: asked.append(k["messages"][0]["content"][1]["text"]) or SimpleNamespace(
        content=[SimpleNamespace(text='{"match": true, "exact": true, "what": "売り場"}')])))
    monkeypatch.setattr(verifier, "_encode_for_review", lambda *a, **k: ("eA==", "image/jpeg"))
    sel = {"no": 1, "query": "Japan supermarket", "topic": "売り場", "sentence": "値段を決め直します。"}
    for asking in (sel, {**sel, "scene": "段落"}):
        assert commons_searcher.photo_shows_topic(client, asking, photo("a"), data=b"x") == (True, "売り場")
    assert commons_searcher.SCENE_JUDGE not in asked[0] and commons_searcher.SCENE_JUDGE in asked[1]
    assert asked[1].replace(commons_searcher.SCENE_JUDGE, "") == asked[0]  # 特定の物を探す文の聞き方は変えない
    assert asked[1].rstrip().endswith("}") and "{scene}" not in asked[0]
    prompts = []
    monkeypatch.setattr(commons_searcher, "claude_query", lambda client, prompt, *a, **k: prompts.append(prompt) or '{"query": "Japan supermarket checkout", "topic": "レジ"}')
    for scene in (False, True):
        assert commons_searcher.suggest_query(None, "文。", "段落", scene)["query"] == "Japan supermarket checkout"
    assert "固有名詞を先頭に" in prompts[0] and "会社名・店名・商品名は使わず" in prompts[1]


def test_ordinary_scenes_do_not_repeat_the_same_photo(monkeypatch):
    queries, shown = [], []
    monkeypatch.setattr(commons_searcher, "search_commons_candidates",
                        lambda query, *a, **k: queries.append(query) or ([photo("old"), photo("a"), photo("b")] if " " in query else [photo("c")]))
    monkeypatch.setattr(commons_searcher, "photo_shows_topic", lambda client, sel, cand: shown.append((sel["no"], cand["title"])) or (True, "売り場"))
    monkeypatch.setattr(commons_searcher, "_translate_queries", lambda *a, **k: {})
    sels = [{"no": n, "query": "Japan supermarket shelf", "topic": "棚", "scene": ""} for n in (1, 2, 3)]
    found = commons_searcher.run_commons_search_for_selections(object(), sels, max_workers=1, used=["https://example.org/File:old"])
    assert sorted(f["source_title"] for f in found.values()) == ["a.jpg", "b.jpg"]  # 前に使った old は使わない
    assert len(shown) == 2 and "Japan" not in queries  # 使った写真は見直さない。1語まで縮めて探さない
    named = [{k: v for k, v in s.items() if k != "scene"} for s in sels]  # 特定の物は、同じ写真を使ってよい（今までどおり）
    assert len(commons_searcher.run_commons_search_for_selections(object(), named, max_workers=1)) == 3


def test_an_ordinary_scene_gives_up_sooner_than_a_particular_thing(monkeypatch):
    """代わりの絵を作れる場面なので、4枚見て無ければあきらめる（1枚の確かめに20秒前後かかる）。探すこともやめる。"""
    queries, shown = [], []
    monkeypatch.setattr(commons_searcher, "search_commons_candidates",
                        lambda query, *a, **k: queries.append(query) or [photo(f"{query} {n}") for n in range(3)])
    monkeypatch.setattr(commons_searcher, "photo_shows_topic", lambda client, sel, cand: shown.append(cand["title"]) or (False, "別の物"))
    monkeypatch.setattr(commons_searcher, "_translate_queries", lambda *a, **k: {})
    for extra, looked in (({"scene": ""}, 4), ({}, 6)):
        queries.clear(), shown.clear()
        assert not commons_searcher.run_commons_search_for_selections(
            object(), [{"no": 1, "query": "Japan supermarket shelf price tags", **extra}], max_workers=1)
        assert len(shown) == looked and len(queries) == 3  # 見終えたら、残りの検索語では探さない


def test_scenes_found_on_the_second_round_also_take_different_photos(monkeypatch):
    """最初の検索語で見つからず、短くした検索語で見つかる場面が続いても、落ちずに別々の写真を使う。"""
    monkeypatch.setattr(commons_searcher, "search_commons_candidates",
                        lambda query, *a, **k: [photo("a"), photo("b"), photo("c")] if query == "Japan supermarket" else [])
    monkeypatch.setattr(commons_searcher, "photo_shows_topic", lambda client, sel, cand: (True, "売り場"))
    monkeypatch.setattr(commons_searcher, "_translate_queries", lambda *a, **k: {})
    logs = []
    found = commons_searcher.run_commons_search_for_selections(
        object(), [{"no": n, "query": "Japan supermarket shelf", "scene": ""} for n in (1, 2, 3)], max_workers=1,
        log=lambda *a: logs.append(" ".join(map(str, a))))
    assert sorted(f["source_title"] for f in found.values()) == ["a.jpg", "b.jpg", "c.jpg"]
    assert not [line for line in logs if "失敗" in line]


def test_two_scenes_deciding_at_the_same_time_take_different_photos(monkeypatch):
    both = threading.Barrier(2, timeout=5)

    def look(client, sel, cand):
        if cand["title"] == "a.jpg":
            both.wait()  # 2つの場面が、同じ写真を同時に確かめ終える
        return True, "売り場"
    monkeypatch.setattr(commons_searcher, "search_commons_candidates", lambda *a, **k: [photo("a"), photo("b")])
    monkeypatch.setattr(commons_searcher, "photo_shows_topic", look)
    found = commons_searcher.run_commons_search_for_selections(
        object(), [{"no": n, "query": "Japan shelf", "scene": ""} for n in (1, 2)], max_workers=2)
    assert sorted(f["source_title"] for f in found.values()) == ["a.jpg", "b.jpg"]


def test_people_in_realistic_images_are_checked_for_broken_arms(episode, monkeypatch):
    seen = []
    monkeypatch.setattr(limb_qa, "check_limbs", lambda path, *a, **k: seen.append(int(Path(path).stem)) or {"ok": True, "problems": []})
    episode.run(limb_check=True, openai_key="dummy", **episode.options)
    assert 7 in seen and 8 not in seen  # 本物の写真は見ない


@pytest.mark.parametrize("channel", ["keizai", "otona"])
def test_changing_the_kind_in_the_progress_page_follows_the_same_rule(by_hand, monkeypatch, channel):  # noqa: F811
    """進み具合の「ルート違い」→「実写風」。この道だけ、決まりが付いていなかった。"""
    by_hand.run()
    settings = app.get_channel(channel)
    monkeypatch.setattr(app, "get_channel", lambda *a: settings)
    no = next(n for n, row in by_hand.rows().items() if row["route"] == "illustration" and row.get("filename"))
    for data in ({"force_route": "realphoto"}, {"force_route": "realphoto"}, {}):  # 続けて描き直しても、重ならずに付いたまま
        answer = _client().post(f"/api/regenerate/{by_hand.dir.name}/{no}", data=data)
        assert answer.status_code == 200, answer.text
        assert by_hand.rows()[no]["route"] == "realphoto"
        assert by_hand.asked[no].count(STAND_IN_PHOTO_RULE) == (channel == "keizai")


def test_a_realistic_image_asked_by_hand_follows_the_same_rule():
    made = lambda **defaults: app._build_scene_fix_prompt("喫茶店の店内です。", "realphoto", 1, "", defaults)  # noqa: E731
    assert STAND_IN_PHOTO_RULE in made(realphoto_after_photo=True)
    assert STAND_IN_PHOTO_RULE not in made()
    assert STAND_IN_PHOTO_RULE not in app._build_scene_fix_prompt("文。", "illustration", 1, "", {"realphoto_after_photo": True})
