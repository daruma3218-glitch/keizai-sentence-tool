"""描く前の設計（2026-12-24）：カラクリの最初の絵を、要点・見せ方・書く言葉を決めてから描く。

「消費税」「ステルス値上げ」で、最初の絵をそのまま使えたのは247枚のうち26枚だった。部品の多い図・単語だけの札・
前後を読まない絵が替えられていた。ほかのチャンネルの作り方は変えない。
"""
import asyncio
import json
import re
from pathlib import Path

import pytest

import generator
import pipeline
import prompter
import scene_plan
import verifier

ROOT = Path(__file__).resolve().parents[1]
CHANNELS = {c["id"]: c for c in json.loads((ROOT / "channels.json").read_text(encoding="utf-8"))["channels"]}
WORLD = CHANNELS["keizai"]["defaults"]["worldview_desc"]


def row(no, sentence, route="diagram", chapter=1, block=1, **extra):
    return {"no": no, "sentence": sentence, "route": route, "chapter_index": chapter, "block_index": block,
            "chapter_title": "第1章", **extra}


SCRIPT = [
    row(1, "ある商店は、税抜 9,259円の商品を売っています。"),
    row(2, "今は税率8%なので、税込みは 1万円です。"),
    row(3, "税率が1%に下がると、税込みは 9,352円になります。", route="diagram"),
    row(4, "この差が、値下げです。", block=2),
    row(5, "先生はこう考えます。", route="illustration", block=2),
]


def answer(no, **extra):
    return {"no": no, "point": "税率が下がると税込みの値段が下がる", "form": "versus", "same_as": None, "parts": ["左の札", "右の札"],
            "image_text": ["税率8%なら 1万円", "税率1%なら 9,352円"], "type": "diagram", "character": False,
            "prompt": "Two price cards. Left 「税率8%なら 1万円」, right 「税率1%なら 9,352円」.", **extra}


def design(monkeypatch, replies, targets=SCRIPT, script=SCRIPT, world=WORLD, **options):
    asked = []

    def query(client, content, system, **kw):
        asked.append("".join(c["text"] for c in content) if isinstance(content, list) else content)
        reply = replies[min(len(asked), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply, ensure_ascii=False)

    monkeypatch.setattr(prompter, "claude_query", query)
    made = prompter.generate_all_prompts(None, targets, title="消費税減税", worldview_desc=world, style_lock=True,
                                         max_workers=1, script=script, **options)
    return made, asked


# ---- どのチャンネルで使うか ----
def test_only_the_channel_with_the_professor_uses_it(monkeypatch):
    monkeypatch.delenv("SCENE_PLAN", raising=False)
    for channel in CHANNELS.values():
        worlds = [channel["defaults"].get("worldview_desc", "")] + [
            s["overrides"].get("worldview_desc", "") for s in channel.get("styles", [])]
        assert any(map(scene_plan.enabled, worlds)) == (channel["id"] == "keizai"), channel["id"]


@pytest.mark.parametrize("value", ["off", "0", "FALSE"])
def test_the_old_way_comes_back_with_one_setting(monkeypatch, value):
    monkeypatch.setenv("SCENE_PLAN", value)
    assert not scene_plan.enabled(WORLD)
    made, asked = design(monkeypatch, [[{"no": 3, "prompt": "A card.", "type": "diagram"}]], targets=[SCRIPT[2]])
    assert "【台本】" not in asked[0] and not scene_plan.is_planned(made[0])


# ---- 台本の前後を読ませる ----
def test_the_script_around_the_scene_is_read(monkeypatch):
    made, asked = design(monkeypatch, [[answer(3)]], targets=[SCRIPT[2]])
    text = asked[0]
    assert "★3：税率が1%に下がると" in text and "　1：ある商店は" in text and "　4：この差が" in text
    assert text.index("★3") < text.index("\n\n", text.index("★3")) < text.index("　4：")  # 段落の切れ目
    assert made[0]["allowed_terms"] == ["税率8%なら 1万円", "税率1%なら 9,352円"]
    assert scene_plan.is_planned(made[0]) and made[0]["diagram_blueprint"]["point"]


def test_the_diagram_mode_keeps_its_own_way(monkeypatch):
    """要所だけを図にする図解モードは、台本を渡さない。種類を人が選ぶので、これまでの作り方のままにする。"""
    made, asked = design(monkeypatch, [[{"no": 3, "prompt": "A diagram.", "type": "diagram"}]], targets=[SCRIPT[2]], script=None)
    assert "【台本】" not in asked[0] and not scene_plan.is_planned(made[0])


def test_the_examples_follow_the_rules_they_teach():
    rules, _ = scene_plan.query([{"no": 1, "sentence": "文"}], [], "題", WORLD)
    for video, line in scene_plan.EXAMPLES:
        form, texts = re.fullmatch(r"「.+?」→ (\w+)｜.+?｜(.+)", line).groups()
        words = re.findall(r"「(.+?)」", texts.split("（")[0])
        assert form in scene_plan.FORMS and len(words) <= {"person": 2, "place": 2, "number": 3, "term": 3}.get(form, 4)
        assert bool(words) != texts.startswith("文字なし") and line in rules


def test_first_pass_distinguishes_range_change_question_and_result(monkeypatch):
    _, asked = design(monkeypatch, [[answer(3)]], targets=[SCRIPT[2]])
    instructions = asked[0]
    for phrase in ("両端を同じ強さ", "変更後の値と変化量", "疑問のまま", "後で明かす答え",
                   "予想の対象時点", "実績と区別", "続きや対の図は配置をそろえる",
                   "金額に比例しない棒や台を敷かない", "前の問いを否定するだけなら", "×は誤解の枠の中だけ",
                   "誤解の札は必ず「？」で終える"):
        assert phrase in instructions
    assert "構図を1枚ごとに変える" not in instructions
    assert "その仮説だけに×を重ね" not in instructions


def test_an_equation_at_a_batch_boundary_keeps_the_terms_and_signs():
    # 前の束で説明された掛け算。次の1枚にも何の結果かと、式が残ること。
    lines = [row(i, "店の話です。") for i in range(1, 8)]
    lines += [row(8, "時給に労働時間を掛けます。"), row(9, "これが賃金です。")]
    batch = scene_plan.batches(lines, 8)[1]
    rules, content = scene_plan.query(batch, lines, "働く時間", WORLD)
    assert "　8：時給に労働時間" in content and "★9：これが賃金" in content
    assert "前の絵も台本も見えない" in rules and "右から左へ移す" in rules
    terms = ["時給", "× 労働時間", "＝ 賃金"]
    item = answer(9, image_text=terms, same_as=8, form="flow",
                  prompt="Read left to right: 「時給」 「× 労働時間」 「＝ 賃金」.")
    made = scene_plan.clean(item, batch[0], scene_plan.script_window(lines, batch))
    assert made["diagram_blueprint"]["same_as"] == 8
    assert made["allowed_terms"] == terms == made["diagram_blueprint"]["labels"]
    prompt = generator._build_full_prompt(made["prompt"], made["type"], allowed_terms=terms,
                                          style_lock=WORLD, planned=True)
    assert all(f"「{term}」" in prompt for term in terms)
    assert "equation signs" in prompt and "only the arrows or operations specified" in prompt
    assert "Show a change with one arrow" not in prompt


def test_range_is_one_focus_and_editing_is_still_explicit():
    terms = ["通常の価格", "約300円", "約450円"]
    rules = scene_plan.text_policy(terms)
    assert "give both sides equal weight" in rules
    assert "Only the single most important word or number" not in rules
    assert "Editor request" in rules and all(rules.count(t) == 1 for t in terms)
    assert "NO text" in scene_plan.text_policy([])


def test_contrast_uses_the_selected_board_and_respects_editor_requests():
    def draw(board, planned=True, terms=("会員限定",), request=""):
        return generator._build_full_prompt("Navy heading." + request, "diagram", allowed_terms=terms,
                                            style_lock=WORLD, planned=planned, board=board)

    check = "white chalk"
    assert check in draw(2) and draw(2).index(check) > draw(2).index("Navy heading.")
    assert "dark lettering on white cards" in draw(2)
    assert all(check not in variant for variant in (
        draw(0), draw(1), draw(2, planned=False), draw(2, terms=[]),
        draw(2, request=scene_plan.editor_request("文字の色を黄色にして")),
    ))


def test_rejection_mark_belongs_to_the_guess_not_the_answer():
    def draw(terms):
        return generator._build_full_prompt("A thought bubble.", "illustration", allowed_terms=terms,
                                            style_lock=WORLD, planned=True)

    rule = "never beside the answer"
    assert rule in draw(["値下げ？", "実際は据え置き"])
    assert rule not in draw(["値下げ？"]) and rule not in draw(["値段", "×個数"])


def test_a_diagram_can_call_for_the_professor_without_the_illustration_flag():
    item = answer(3, prompt="Two price cards. The professor stands to the right.")
    made = scene_plan.clean(item, SCRIPT[2], "8% 1万円 1% 9,352円")
    assert made["type"] == "diagram" and not made["character"]
    assert generator.depicts_recurring_character(made["prompt"], made["type"], WORLD)
    assert not generator.depicts_recurring_character("Two price cards, no professor.", made["type"], WORLD)


def test_a_single_scene_without_the_script_reads_its_paragraph(monkeypatch):
    target = {**SCRIPT[3], "block_text": "この差が、値下げです。648円です。"}
    made, asked = design(monkeypatch, [[answer(4, image_text=["値下げは 648円"], prompt="A card 「値下げは 648円」.")]],
                         targets=[target], script=[])
    assert "この文のある段落：この差が、値下げです。648円です。" in asked[0]
    assert made[0]["allowed_terms"] == ["値下げは 648円"]


def test_a_paragraph_is_not_split_between_two_requests():
    rows = [row(n, "文", block=1 + (n > 5)) for n in range(1, 11)]
    assert [[r["no"] for r in b] for b in scene_plan.batches(rows, 8)] == [[1, 2, 3, 4, 5], [6, 7, 8, 9, 10]]
    long = [row(n, "文") for n in range(1, 20)]
    assert [len(b) for b in scene_plan.batches(long, 8)] == [8, 8, 3]
    unknown = [{"no": n, "sentence": "文"} for n in range(1, 11)]  # 段落の分からない行は、これまでどおり数で分ける
    assert [len(b) for b in scene_plan.batches(unknown, 8)] == [8, 2]


# ---- 数字と名前だけは、台本にある物か確かめる ----
SOURCE = "150円のまま量を60グラムから55グラムに減らすと、グラムあたりの単価は、およそ9.1％の値上げです。フランスでは4万4,659円。"


@pytest.mark.parametrize("text, allowed", [
    ("およそ9.1%の値上げ", True), ("1グラムあたり およそ9.1％の値上げ", True), ("2つの袋", True), ("４万4659円", True),
    ("フランスの店", True), ("10%の値上げ", False), ("5円の差", False), ("ドイツの店", False), ("2026年", False),
])
def test_numbers_and_names_must_be_in_the_script(text, allowed):
    assert bool(scene_plan.not_in_script(text, SOURCE)) != allowed


def test_a_made_up_number_is_asked_again_once_for_that_scene_only(monkeypatch):
    wrong = answer(3, image_text=["値下げは 648円"], prompt="A card 「値下げは 648円」.")
    fixed = answer(3, image_text=["税込みの値段が下がる"], prompt="A card 「税込みの値段が下がる」.")
    made, asked = design(monkeypatch, [[answer(2), wrong], [fixed]], targets=SCRIPT[1:3])
    assert len(asked) == 2 and "台本に無い数字：648" in asked[1] and '"no": 2' not in asked[1]
    assert made[1]["allowed_terms"] == ["税込みの値段が下がる"] and "648" not in made[1]["prompt"]


@pytest.mark.parametrize("second", ["same", RuntimeError("no answer")])
def test_a_made_up_number_is_never_drawn(monkeypatch, second):
    wrong = answer(3, image_text=["税率1%なら 9,352円", "値下げは 648円"], prompt="Cards 「税率1%なら 9,352円」 and 「値下げは 648円」.")
    made, _ = design(monkeypatch, [[wrong], [wrong] if second == "same" else second], targets=[SCRIPT[2]])
    assert made[0]["allowed_terms"] == ["税率1%なら 9,352円"] and "648" not in made[0]["prompt"]
    assert made[0]["diagram_blueprint"]["dropped"] == ["値下げは 648円"]
    assert not made[0].get("prompt_fallback")


def test_a_scene_without_an_answer_gets_the_simple_prompt(monkeypatch):
    made, _ = design(monkeypatch, [[answer(2)]], targets=SCRIPT[1:3])
    assert not made[0].get("prompt_fallback") and made[1]["prompt_fallback"]


# ---- 見せ方と種類 ----
@pytest.mark.parametrize("given, form, kind", [
    ("diagram", "person", "illustration"), ("diagram", "term", "illustration"), ("illustration", "versus", "diagram"),
    ("diagram", "flow", "diagram"), ("diagram", "number", "diagram"), ("realphoto", "versus", "realphoto"), ("map", "person", "map"),
])
def test_the_form_decides_the_kind_but_never_photos_or_maps(given, form, kind):
    made = scene_plan.clean(answer(3, form=form, type="diagram", character=True), row(3, "文", route=given), "8% 1万円 1% 9,352円")
    assert made["type"] == kind and made["character"] == (kind == "illustration")
    assert bool(made["allowed_terms"]) == (kind not in ("realphoto", "map"))


def test_a_dropped_text_leaves_no_empty_sign():
    texts = ["参議院 特別委員会", "12月10日時点", "まだ審議中"]
    prompt = "A sign 「参議院 特別委員会」. A placard: the upper line reads 「12月10日時点」, the lower line reads 「まだ審議中」 in red. A card 「25%」."
    made = scene_plan.clean(answer(3, form="place", image_text=[*texts, "25%"], prompt=prompt), row(3, "文"), "12月10日時点では、まだ参議院で審議中です。")
    assert made["allowed_terms"] == texts and "reads 「まだ審議中」 in red" in made["prompt"]  # 多くても4つまでは、そのまま書かせる
    assert "A card nothing (no letters there)." in made["prompt"] and made["diagram_blueprint"]["dropped"] == ["25%"]
    assert scene_plan.with_texts(made["prompt"], texts, texts[:2]).count("reads nothing (no letters there) in red") == 1


def test_removing_a_text_keeps_a_longer_text_that_contains_it():
    made = scene_plan.clean(answer(3, image_text=["税率1%なら 9,352円", "9,352円 648円"], prompt="「税率1%なら 9,352円」 「9,352円 648円」"),
                            row(3, "文"), "1% 9,352円")
    assert "「税率1%なら 9,352円」" in made["prompt"] and "648" not in made["prompt"]


def test_removing_a_number_does_not_break_other_numbers():
    made = scene_plan.clean(answer(3, image_text=["50"], prompt="A shop of the 1950s. A sign 「50」 next to 50 coins and 2.50 dollars."), row(3, "文"), "")
    assert "1950s" in made["prompt"] and "2.50" in made["prompt"] and "「50」" not in made["prompt"] and " 50 coins" not in made["prompt"]


@pytest.mark.parametrize("blueprint", [None, "図", ["plan"], {}, {"structure": "flow"}])
def test_other_records_are_not_taken_for_a_plan(blueprint):
    assert not scene_plan.is_planned({"diagram_blueprint": blueprint})


# ---- 絵を描く AI への決まり ----
def test_the_drawing_rules_match_the_plan():
    old = generator._build_full_prompt("A card.", "diagram", allowed_terms=["値下げ"], style_lock=WORLD)
    new = generator._build_full_prompt("A card.", "diagram", allowed_terms=["値下げは 648円"], style_lock=WORLD, planned=True)
    assert "Use 3-5 connected elements" in old and generator._ACCENT_MARKS_RULE in old
    for gone in ("3-5 connected", "3 to 5", "cause -> effect", generator._ACCENT_MARKS_RULE):
        assert gone not in new
    assert "at most three large parts" in new and "1. 「値下げは 648円」" in new and scene_plan.NO_ACCENT_MARKS in new
    assert WORLD.strip()[:80] in new and "16:9 landscape" in new  # 画風と大きさの決まりは、そのまま
    assert "NO text in this image" in generator._build_full_prompt("A shop.", "illustration", style_lock=WORLD, planned=True)


def test_the_generator_uses_the_plan_only_for_planned_scenes(tmp_path, monkeypatch):
    drawn = {}
    gen = generator.ParallelImageGenerator(provider=generator.PROVIDER_GPT_IMAGE, openai_api_key="test-only", concurrency=1,
                                           style_lock_text=WORLD)

    def dispatch(prompt, path, *args):
        drawn[Path(path).stem] = prompt
        from PIL import Image
        Image.new("RGB", (32, 18), "white").save(path)
        return True, ""

    monkeypatch.setattr(gen, "_dispatch_sync_generate", dispatch)
    planned = scene_plan.clean(answer(3), SCRIPT[2], "8% 1万円 1% 9,352円")
    entries = [{"index": 1, "prompt": "A card.", "type": "diagram", "allowed_terms": ["値下げ"]},
               {"index": 3, **{k: planned[k] for k in ("prompt", "type", "allowed_terms", "diagram_blueprint")}}]
    assert all(r["success"] for r in asyncio.run(gen.generate_all(entries, tmp_path / "out")))
    assert "at most three large parts" in drawn["3"] and "at most three large parts" not in drawn["1"]


# ---- 数字の札 ----
@pytest.mark.parametrize("spec, card", [
    ({"chart_type": "big_number", "series": [{"label": "割合", "value": 82}]}, True),
    ({"chart_type": "comparison", "series": [{"label": "前", "value": 6}, {"label": "後", "value": 5}]}, True),
    ({"chart_type": "bar", "series": [{"label": str(n), "value": n} for n in range(3)]}, False),
    ({"chart_type": "line", "series": [{"label": "1", "value": 1}, {"label": "2", "value": 2}], "research": True}, False),
    (None, False),
])
def test_only_one_or_two_numbers_become_a_planned_card(spec, card):
    assert scene_plan.is_number_card(spec) == card


# ---- できた絵の見直し ----
def test_the_reviewer_does_not_ask_for_more_parts(tmp_path):
    from PIL import Image
    path = tmp_path / "1.png"
    Image.new("RGB", (640, 360), "white").save(path)
    asked = []

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                asked.append(kw["messages"][0]["content"][-1]["text"])
                block = type("B", (), {"text": '{"ok": true, "reason": "よい", "issue_tags": [], "fix_hint": ""}'})
                return type("R", (), {"content": [block]})

    planned = scene_plan.clean(answer(3), SCRIPT[2], "8% 1万円 1% 9,352円")["diagram_blueprint"]
    verifier.verify_image(Client, path, "文", diagram_blueprint=planned)
    verifier.verify_image(Client, path, "文", diagram_blueprint={"structure": "flow"})
    assert scene_plan.REVIEW_JA in asked[0] and scene_plan.REVIEW_JA not in asked[1]
    assert "必須条件の欠落" in asked[0] and "許可文字自体の修正" in asked[0]
    assert "文字色や×の位置" in asked[0] and "文字色や×の位置" not in asked[1]
    assert "並列や範囲に不要な矢印を求めず" in asked[0] and "ラベルと矢印を順に追う" not in asked[0]
    assert "ラベルと矢印を順に追う" in asked[1] and "okがfalseのとき必須" in asked[1]


# ---- 選んだ枚数まで、どの場面にも絵を付ける ----
def make_pipeline(tmp_path, world=WORLD, **options):
    return pipeline.SentencePipeline("dummy", tmp_path, verify_diagrams=False, coverage_mode="scene",
                                     **{"beat_mode": True, "style_lock": True, "worldview_desc": world, **options})


def fill(tmp_path, budget, count=265, world=WORLD, **options):
    """「消費税」と同じ形（話のまとまりごとに1枚＋つなぎの文）で配分し、足した後の場面と種類を返す。"""
    from allocator import allocate
    rows = [row(n, "文です。", route="skip" if n % 9 == 0 else "diagram", chapter=n // 40) for n in range(1, count + 1)]
    routes = {r["no"]: {"route": r["route"], "importance": 1 if r["route"] == "skip" else 2 + r["no"] % 4,
                        "beat": "new" if r["no"] % 2 else "continue"} for r in rows}
    alloc = allocate(rows, routes, max_diagrams=budget)
    before = {no for no, a in alloc.items() if a["display"] == "image"}
    added = make_pipeline(tmp_path, world, max_diagrams=budget, **options)._fill_scenes(rows, routes, alloc)
    return rows, routes, alloc, before, added


def test_every_scene_gets_a_picture_up_to_the_number_asked_for(tmp_path):
    rows, routes, alloc, before, added = fill(tmp_path, 300)
    assert len(before) < 200 and added == 265 - len(before)
    assert all(a["display"] == "image" for a in alloc.values())
    assert not any(r["route"] == "skip" or routes[r["no"]]["route"] == "skip" for r in rows)


def test_a_smaller_number_is_kept_and_important_scenes_come_first(tmp_path):
    rows, routes, alloc, before, added = fill(tmp_path, 180)
    drawn = {no for no, a in alloc.items() if a["display"] == "image"}
    assert len(drawn) == 180 and before <= drawn and added == 180 - len(before)
    left = [routes[no]["importance"] for no in alloc if no not in drawn]
    assert max(left) <= min(routes[no]["importance"] for no in drawn - before)
    assert any(routes[r["no"]]["route"] == "skip" for r in rows)  # 選ばれなかったつなぎの文は、そのまま


def test_nothing_is_added_when_the_number_is_used_up(tmp_path):
    *_, before, added = fill(tmp_path, 40)
    assert added == 0 and len(before) == 40


def test_the_same_lines_of_every_video_use_the_clips_the_team_already_has(tmp_path):
    fixed = ["この動画は、実際に大学で経済や財政について教えている経済学者の監修のもとで制作しています。", "面白そうと感じたら、ぜひチャンネル登録をお願いします。",
             "では、始めましょう。", "動画を見た感想や疑問、これから聞いてみたい話題など、ぜひコメント欄に書いてください。",
             "皆さんからの疑問や考えが集まると、さらに新たな気づきをもたらしてくれます。", "次回も経済を探究するための動画をお届けします。",
             "チャンネル登録・高評価ボタンを押してお待ちください！"]
    ordinary = ["そう感じるのは、自然なことだと思います。", "この商品は海外でも高評価を受けています。", "専門家の監修のもと、価格が決められました。"]
    rows = [row(n, s, route="skip") for n, s in enumerate(fixed + ordinary, 1)]
    routes = {r["no"]: {"route": "skip", "importance": 1} for r in rows}
    alloc = {r["no"]: {"display": "none", "importance": 1} for r in rows}
    assert make_pipeline(tmp_path, max_diagrams=300)._fill_scenes(rows, routes, alloc) == len(ordinary)
    assert [no for no, a in alloc.items() if a["display"] == "image"] == [len(fixed) + n for n in (1, 2, 3)]


def test_the_setting_to_leave_out_connecting_lines_is_kept(tmp_path):
    rows, routes, alloc, _, _ = fill(tmp_path, 300, skip_decorative=True)
    assert all((alloc[r["no"]]["display"] == "image") == (r["route"] != "skip") for r in rows)


@pytest.mark.parametrize("options, saved, answer", [
    ({}, None, True), ({"world": "ANOTHER WORLD"}, None, False), ({"beat_mode": False}, None, False), ({"style_lock": False}, None, False),
    ({"resume": True}, None, True),                                    # 配分の前に止まった回の再開
    ({"resume": True}, {"items": []}, False),                          # 前からある回は、始めた時の配分のまま
    ({"resume": True}, {"every_scene": True, "items": []}, True),      # この作り方で始めた回の再開
    ({}, {"items": []}, True),                                         # 作り直し（再開でない）
])
def test_only_new_runs_of_the_channel_fill_every_scene(tmp_path, monkeypatch, options, saved, answer):
    monkeypatch.delenv("SCENE_PLAN", raising=False)
    if saved is not None:
        (tmp_path / "allocation.json").write_text(json.dumps(saved), encoding="utf-8")
    assert make_pipeline(tmp_path, **options)._draws_every_scene() == answer
    monkeypatch.setenv("SCENE_PLAN", "off")  # 元に戻した後も、この作り方で始めた回の再開だけは、始めた時の配分に従う（描いた絵を隠さない）
    assert make_pipeline(tmp_path, **options)._draws_every_scene() == bool(options.get("resume") and (saved or {}).get("every_scene"))
