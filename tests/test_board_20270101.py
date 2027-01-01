"""コードで描く図（board_draw）・主役の絵の決まり・写真の札（photo_card）・図の手直し（board_edit）（2027-01-01 カラクリ）。

AI は全部偽物で動かす（外へは出ない）。描く所・設計・工程・素材の候補は本物を通す。
"""
import json
import re

import pytest
from PIL import Image, ImageChops

import board_draw
import board_edit
import commons_searcher
import job_control
import material_store as store
import photo_card
import pipeline as plmod
import prompter
import quote_searcher
import scene_plan
import verifier
import web_searcher
from test_scene_plan import WORLD, answer, design, row
from test_scene_plan_redo import job, sent, studio  # noqa: F401
from test_stop_and_resume import Studio

VALUE = {"kind": "value", "picture": "people3", "caption": "専門家74人", "flag": "2025年末", "label": "平均予想", "value": "4万1807円"}
CARDS = {"kind": "cards", "cards": [{"head": "予想が", "arrow": "up", "tone": "yellow", "text": "高い年ほど"},
                                    {"head": "実際も", "arrow": "up", "tone": "navy", "text": "高い？"}], "join": ["？"]}


# ---- 描く ----
def test_every_example_can_be_drawn_and_uses_only_words_of_its_sentence(tmp_path):
    for i, (text, board) in enumerate(scene_plan.BOARD_EXAMPLES):
        made, why = board_draw.clean(board)
        assert made and not why, (text, why)
        form = "flow" if board["kind"] == "cards" else "number"  # 札を並べる図（式・流れ・比べる）は、札ごとに絵1つまで
        assert not scene_plan.problems({"board": board, "form": form}, text), text
        board_draw.draw(made, tmp_path / f"{i}.png", key=i)
        with Image.open(tmp_path / f"{i}.png") as image:
            assert image.size == (1920, 1080) and image.mode == "RGB"
            assert ImageChops.difference(image, Image.new("RGB", image.size, image.getpixel((2, 2)))).getbbox()  # 白紙でない


def test_every_picture_in_the_list_has_a_file_or_is_drawn_by_code():
    names = board_draw.pictures()
    assert len(names) > 100 and set(names) == set(board_draw.JA)
    assert all(len(ja) <= 20 for ja in names.values())


@pytest.mark.parametrize("raw, word", [
    ({"kind": "value", "label": "平均予想", "value": "4万円"}, "picture"),                  # 金額だけの図は通さない（主役の絵が要る）
    ({**VALUE, "picture": "unicorn"}, "unicorn"),
    ({"kind": "bars", "bars": [{"label": "予想", "value": "4万円"}, {"label": "実際", "value": "5万円"}]}, "picture"),
    ({"kind": "steps", "steps": [{"value": "4万円"}, {"value": "5万円"}]}, "picture"),
    ({"kind": "cards", "cards": [{"head": "片方"}, {"head": "もう片方"}]}, ""),              # 中身の無い札
    ({"kind": "mystery"}, ""),
    ({"kind": "gauge", "left": "0%", "right": "100%", "at": 0.7}, "value"),
    ("文字", ""),
])
def test_a_board_that_cannot_be_drawn_well_comes_back_with_a_reason(raw, word):
    made, why = board_draw.clean(raw)
    assert made is None and why and word in why


def test_after_asking_again_an_unknown_picture_is_replaced_instead_of_dropped():
    made, _ = board_draw.clean({**VALUE, "picture": "unicorn"}, strict=False)
    assert made and made["picture"] in board_draw.pictures()


def test_only_brackets_around_the_whole_words_are_taken_off():
    for given, kept in (("「平均予想」", "平均予想"), ("「上がる」と言った確率", "「上がる」と言った確率"), ("「上がる」と「下がる」", "「上がる」と「下がる」")):
        assert board_draw.clean({**VALUE, "label": given})[0]["label"] == kept


def test_a_number_and_its_unit_stay_on_the_same_line():
    for text, kept in (("差は*9ポイント*に広がる", "9ポイントに"), ("3か月で上がった", "3か月で"), ("およそ20万ドルの利益", "20万ドルの"), ("*1万2000円*以上低い", "1万2000円")):
        assert kept in ["".join(c for c, _ in token) for token in board_draw._tokens(board_draw._marks(text))], text


def drawn_words(board):
    """描いた言葉と、その置き場所。"""
    found, real = [], board_draw.Pen.rows

    def rows(self, box, lines, size, style, *a, **kw):
        found.append(("".join(c for line in lines for c, _ in line), box, size))
        return real(self, box, lines, size, style, *a, **kw)
    board_draw.Pen.rows = rows
    try:
        board_draw.draw(board_draw.clean(board)[0], drawn_words.path)
    finally:
        board_draw.Pen.rows = real
    return found


@pytest.mark.parametrize("bars", [("10%", "8%"), ("10%", "1%"), ("1%", "10%"), ("20円", "90円"), ("5万7350円", "7万2366円34銭")])
def test_words_on_bars_stay_inside_and_apart(tmp_path, bars):
    """差の言葉が隣の棒に重なる・数字が上にはみ出す、が試し描きで出ていた（2027-01-01）。"""
    drawn_words.path = tmp_path / "1.png"
    words = drawn_words({"kind": "bars", "title": "店内と持ち帰り", "when": "減税後", "picture": "receipt", "diff": "*差は*広がる",
                         "bars": [{"label": "店内で飲食", "value": bars[0]}, {"label": "持ち帰り", "value": bars[1]}]})
    boxes = {text: box for text, box, _ in words}
    assert all(y0 >= 0 and y1 <= 1080 and x0 >= 0 and x1 <= 1920 for x0, y0, x1, y1 in boxes.values())
    gap = next(box for text, box in boxes.items() if text.startswith("差は"))
    for text in ("店内で飲食", "持ち帰り", *bars):
        x0, y0, x1, y1 = boxes[text]
        assert x1 <= gap[0] + 40 or y0 >= gap[3] - 1 or y1 <= gap[1] + 1, (text, boxes[text], gap)
        assert y0 >= 150, (text, boxes[text])  # 上の題と「いつ」の札に重ねない


LONG = {"title": "11月30日までの最高値と*予想の平均*", "when": "2026年11月の見直し"}
STEP, BAR = {"label": "はじめの予想の平均", "why": "AI・半導体が好調"}, {"label": "11月30日の最高値"}


@pytest.mark.parametrize("board", [
    {**LONG, "kind": "value", "picture": "people3", "caption": "投資の専門家106人", "flag": "2026年の年末", "label": "6万円を超える高値予想の人数", "value": "7万2366円34銭", "note": "1日で*3191円37銭*の上昇"},
    {**LONG, "kind": "steps", "steps": [{**STEP, "value": f"{n}万8000円"} for n in (5, 6, 6.5, 7, 7.2)], "focus": 5, "change": "*1万7000円*の上昇"},
    {**LONG, "kind": "steps", "picture": "office", "caption": "野村證券", "steps": [{"value": "150円", "label": "春"}, {"value": "160円", "why": "原料高"}, {"value": "170円", "why": "物流費"}], "change": "*20円*の上昇"},
    {**LONG, "kind": "steps", "picture": "office", "steps": [{"value": "7万円", "label": "8月の予想"}, {"value": "6万2000円", "label": "11月の予想"}], "change": "*8000円*引き下げ"},
    {**LONG, "kind": "bars", "picture": "receipt", "caption": "同じ料理", "bars": [{**BAR, "value": f"{n}円"} for n in (20, 90, 1080, 1100)], "diff": "*4.5倍*の差に広がる"},
    {**LONG, "kind": "cards", "cards": [{"head": "利益の見通し", "picture": "coins", "value": "1,080円", "text": "東証全体の*1株当たり*", "arrow": "up"}] * 4, "join": ["×", "＝", "→"]},
    {**LONG, "kind": "gauge", "left": "マイナス1", "center": "ゼロ", "right": "プラス1", "at": 0.02, "cards": [{"head": "予想の上昇率", "text": "高い年ほど", "arrow": "up"}, {"head": "実際の上昇率", "text": "低い年が多い", "arrow": "down"}]},
    {**LONG, "kind": "gauge", "left": "0%", "center": "50%", "right": "100%", "at": 0.98, "value": "98.5%"},
    {**LONG, "kind": "range", "picture": "skyscrapers", "caption": "金融機関11社", "low": "5万3000円", "high": "6万1000円"},
    {**LONG, "kind": "list", "items": [{"text": "企業の利益の見通しが上がったか", "arrow": "up"}] * 4},
    {"kind": "talk", "professor": "think", "picture": "skyscrapers", "lines": ["日本企業の業績が", "*悪くなる？*"]},
    {"kind": "talk", "professor": "think", "mark": "✕", "lines": ["予想を下げたのは", "*業績悪化のため？*"]},
])
def test_long_words_stay_on_the_picture_and_never_overlap(tmp_path, board):
    drawn_words.path = tmp_path / "1.png"
    made = drawn_words(board)
    spots = [(text, (x0 + x1) / 2 - 1, (y0 + y1) / 2, size) for text, (x0, y0, x1, y1), size in made]
    assert made and all(0 < x < 1920 and size * 0.4 < y < 1080 - size * 0.4 and size >= 30 for _, x, y, size in spots), spots
    for i, (text, x, y, size) in enumerate(spots):
        for other, x2, y2, size2 in spots[i + 1:]:
            assert abs(x - x2) > 60 or abs(y - y2) > (size + size2) * 0.42, (text, other)


def test_a_difference_said_in_the_sentence_is_always_on_the_board():
    board = {"kind": "steps", "picture": "basket", "steps": [{"label": "税率8%", "value": "1万800円"}, {"label": "税率1%", "value": "1万100円"}]}
    row = {"no": 5, "route": "diagram", "sentence": "1万800円が1万100円になるので、安くなるのは700円です。"}
    made = scene_plan.clean({"no": 5, "form": "flow", "board": board}, row, row["sentence"] + "税率8%税率1%")
    assert scene_plan.board_of(made)["change"] == "差は*700円*"
    board["steps"][1]["change"] = "*700円*安くなる"  # 段の中に書いてきても、図に出す
    assert board_draw.clean(board)[0]["change"] == "*700円*安くなる"
    bars = {"kind": "bars", "picture": "bento", "bars": [{"label": "持ち帰り", "value": "8%"}, {"label": "店内", "value": "10%"}]}
    assert scene_plan._missing_gap(bars, "税率の差は2ポイント。") == "2ポイント"
    assert scene_plan._missing_gap(bars, "ここに2人が来ました。") == ""


@pytest.mark.parametrize("board", [board for _, board in scene_plan.BOARD_EXAMPLES])
def test_a_stored_board_can_be_cleaned_again_without_changing(board):
    """言い直しと手直しは、残してある board を AI に見せて書き直させる。番号などが1つずれない。"""
    once, why = board_draw.clean(board)
    assert once, why
    assert board_draw.clean(once) == (once, "")


def test_a_small_change_keeps_the_same_picture_and_a_cross_stands_alone():
    few = {"kind": "change", "before": {"picture": "coins_few"}, "after": {"picture": "coins_many"}, "arrow": "up"}
    assert [board_draw.clean({**few, "text": "少し上げた"})[0][k]["picture"] for k in ("before", "after")] == ["coins", "coins"]
    assert board_draw.clean({**few, "text": "大きく増えた"})[0]["after"]["picture"] == "coins_many"
    talk = board_draw.clean({"kind": "talk", "professor": "think", "picture": "document", "mark": "✕", "lines": ["業績の悪化？"]})[0]
    assert "picture" not in talk and talk["mark"] == "✕"


def test_two_close_values_are_not_drawn_as_half():
    def heights(*values):
        tops = []
        real = board_draw.Pen.block
        board_draw.Pen.block = lambda self, x0, y0, x1, y1, pale=False: tops.append(y1 - y0)
        try:
            board, why = board_draw.clean({"kind": "steps", "picture": "basket", "steps": [{"value": v} for v in values]})
            assert board, why
            board_draw.draw(board, str(heights.path))
        finally:
            board_draw.Pen.block = real
        return tops
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        heights.path = folder + "/1.png"
        near, far = heights("1万800円", "1万100円"), heights("20円", "90円")
    assert near[1] / near[0] > 0.8 and far[0] / far[1] < 0.5


def test_the_picture_on_a_card_stays_large_with_words_and_a_number(tmp_path):
    sizes, real = [], board_draw.Pen.picture
    board_draw.Pen.picture = lambda self, name, box, *a, **k: sizes.append((name, box[3] - box[1])) or real(self, name, box, *a, **k)
    try:
        board_draw.draw(board_draw.clean({"kind": "cards", "title": "ランチの税込価格", "when": "減税後", "join": ["＋", "＝"], "cards": [
            {"head": "税抜価格", "value": "1万円", "text": "変えない場合", "picture": "basket"},
            {"head": "消費税", "value": "100円", "picture": "coins"}, {"head": "税込価格", "value": "1万100円", "picture": "bills", "result": True}]})[0], str(tmp_path / "1.png"))
    finally:
        board_draw.Pen.picture = real
    assert len(sizes) == 3 and all(high > 170 for _, high in sizes), sizes


def test_arrows_and_pictures_point_the_same_way():
    cards = [{"head": "倍率", "picture": "meter", "arrow": "down"}, {"head": "予想", "picture": "bar_chart", "arrow": "down"},
             {"head": "実際", "picture": "line_down", "arrow": "up"}]
    made, _ = board_draw.clean({"kind": "cards", "cards": cards})
    assert [c["picture"] for c in made["cards"]] == ["meter_down", "line_down", "line_up"]


def test_the_professor_does_not_stand_beside_the_main_picture_of_an_amount():
    assert "professor" not in board_draw.clean({**VALUE, "professor": "palm"})[0]
    assert board_draw.clean({**CARDS, "professor": "palm"})[0]["professor"] == "palm"


def test_the_same_board_looks_the_same_every_time(tmp_path):
    made, _ = board_draw.clean(VALUE)
    for name in ("a.png", "b.png"):
        board_draw.draw(made, tmp_path / name, tint=board_draw.tint_for(WORLD, 1002), key=7)
    assert (tmp_path / "a.png").read_bytes() == (tmp_path / "b.png").read_bytes()


def test_words_can_be_replaced_without_touching_the_rest():
    made, _ = board_draw.clean(VALUE)
    new = board_draw.replace_texts(made, {"4万1807円": "4万2000円"})
    assert new == {**made, "value": "4万2000円"} and made["value"] == "4万1807円"


# ---- 設計 ----
SCRIPT = [row(1, "2025年末の日経平均について、専門家74人の平均予想は、4万1807円でした。"),
          row(2, "店の人は、値札を貼り替えるのに疲れています。", route="illustration")]


def test_a_board_scene_needs_no_picture_prompt(monkeypatch):
    replies = [[{"no": 1, "point": "平均予想", "form": "number", "same_as": None, "board": VALUE},
                answer(2, form="person", type="illustration", image_text=[], prompt="A tired shop owner.")]]
    (number, person), asked = design(monkeypatch, replies, SCRIPT, SCRIPT)
    assert len(asked) == 1 and scene_plan.board_of(number) and scene_plan.is_planned(number)
    assert number["type"] == "diagram" and "4万1807円" in number["allowed_terms"] and "4万1807円" in number["prompt"]
    assert person["prompt"].startswith("A tired") and scene_plan.board_of(person) is None
    assert "board の形" in asked[0] and "people3" in asked[0] and "主役の絵" in asked[0]


@pytest.mark.parametrize("first, reason", [
    ({"board": {**VALUE, "value": "9万円"}}, "台本に無い数字"),
    ({"board": {**VALUE, "picture": "unicorn"}}, "unicorn"),
    ({"prompt": "A big number 「4万1807円」.", "image_text": ["4万1807円"], "type": "diagram"}, "主役の絵"),
])
def test_what_cannot_be_used_is_asked_again_once(monkeypatch, first, reason):
    base = {"no": 1, "point": "平均予想", "form": "number", "same_as": None}
    (made,), asked = design(monkeypatch, [[{**base, **first}], [{**base, "board": VALUE}]], SCRIPT[:1], SCRIPT)
    assert len(asked) == 2 and reason in asked[1] and scene_plan.board_of(made)["value"] == "4万1807円"


def test_a_number_scene_has_one_main_picture_even_with_two_numbers(monkeypatch):
    two = {"no": 1, "point": "平均予想", "form": "number", "same_as": None, "board": {"kind": "cards", "join": ["→"], "cards": [
        {"head": "専門家", "picture": "people3", "value": "74人"}, {"head": "平均予想", "picture": "stock_board", "value": "4万1807円", "result": True}]}}
    (made,), asked = design(monkeypatch, [[two], [two]], SCRIPT[:1], SCRIPT)
    assert len(asked) == 2 and "主役の絵は1つだけ" in asked[1]
    assert [c.get("picture") for c in scene_plan.board_of(made)["cards"]] == [None, "stock_board"]
    (made,), asked = design(monkeypatch, [[{**two, "form": "versus"}]], SCRIPT[:1], SCRIPT)
    assert len(asked) == 1 and len(scene_plan._card_pictures(scene_plan.board_of(made))) == 2  # 比べる場面は、札ごとに1つまで


def test_a_difference_said_in_the_sentence_must_be_on_the_board(monkeypatch):
    script = [row(1, "予想は8月の7万円から6万2000円へと、8000円引き下げられました。"), row(2, "税率は10%と8%で、差は2ポイントです。")]
    steps = {"kind": "steps", "picture": "office", "steps": [{"label": "8月", "value": "7万円"}, {"value": "6万2000円"}]}
    bars = {"kind": "bars", "picture": "receipt", "bars": [{"label": "店内", "value": "10%"}, {"label": "持ち帰り", "value": "8%"}]}
    first = [{"no": 1, "form": "flow", "board": steps}, {"no": 2, "form": "number", "board": bars}]
    steps = {**steps, "steps": [steps["steps"][0], {"value": "6万2000円", "change": "*8000円*引き下げ"}]}
    second = [{"no": 1, "form": "flow", "board": {**steps, "change": "*8000円*引き下げ"}}, {"no": 2, "form": "number", "board": {**bars, "diff": "差は*2ポイント*"}}]
    made, asked = design(monkeypatch, [first, second], script, script)
    assert len(asked) == 2 and "8000円」が図に無い" in asked[1] and "2ポイント」が図に無い" in asked[1]
    assert all(word in made[i]["allowed_terms"] for i, word in enumerate(("8000円引き下げ", "差は2ポイント")))
    assert not scene_plan._missing_gap(second[1]["board"], script[1]["sentence"])
    assert not scene_plan._missing_gap(bars, "税率は10%と8%です。")


def test_a_number_picture_with_its_one_main_picture_is_not_asked_again(monkeypatch):
    base = {"no": 1, "point": "平均予想", "form": "number", "same_as": None, "type": "diagram", "image_text": ["4万1807円"],
            "main_picture": "専門家の集まり", "prompt": "Three experts behind a sign 「4万1807円」."}
    (made,), asked = design(monkeypatch, [[base]], SCRIPT[:1], SCRIPT)
    assert len(asked) == 1 and made["prompt"].startswith("Three experts")


def test_a_made_up_number_is_never_drawn_on_a_board(monkeypatch):
    wrong = [{"no": 1, "form": "number", "board": {**VALUE, "label": "差は3万円"}}]
    (made,), asked = design(monkeypatch, [wrong, wrong], SCRIPT[:1], SCRIPT)
    assert len(asked) == 2 and not any("3万円" in t for t in board_draw.texts(scene_plan.board_of(made) or {}))


def test_boards_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("BOARD_DRAW", "off")
    reply = [answer(1, form="number", main_picture="専門家", image_text=["4万1807円"], board=VALUE, prompt="Experts and 「4万1807円」.")]
    (made,), asked = design(monkeypatch, [reply], SCRIPT[:1], SCRIPT)
    assert scene_plan.board_of(made) is None and made["prompt"].startswith("Experts") and "board の形" not in asked[0]


def test_photos_and_maps_stay_what_they_are(monkeypatch):
    reply = [answer(1, form="number", board=VALUE, prompt="A photo of an office.")]
    (made,), _ = design(monkeypatch, [reply], [row(1, SCRIPT[0]["sentence"], route="realphoto")], SCRIPT)
    assert scene_plan.board_of(made) is None and made["type"] == "realphoto"


# ---- 工程 ----
class Episode(Studio):
    """1・2 は図の設計、3 はイラスト、4 は写真（見つかる）、5 は写真が無くて代わりに描く場面（図の設計になる）。6〜24 はイラスト。"""
    KINDS = {1: "diagram", 2: "diagram", 3: "illustration", 4: "web_photo", 5: "web_photo", **{n: "illustration" for n in range(6, 25)}}
    BOARDS = {"1": {**VALUE, "flag": "", "caption": "", "label": "値段", "value": "1円"},
              "2": {**CARDS}, "5": {"kind": "words", "picture": "office", "lines": ["会社の", "*話*"]}}

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.reviews, self.asked, self.wrong, self.sent = [], [], {}, []
        monkeypatch.setattr(plmod, "split_manuscript", lambda *a, **k: {
            "analysis": {"title": "値段"}, "chapters": [{"title": "第1章", "blocks": []}], "total_sentences": len(self.KINDS),
            "rows": [{"no": n, "sentence": f"{n}つ目の会社の値段は{n}円で、予想が高い年ほど実際も高い話です。", "chapter_title": "第1章", "chapter_index": 1,
                      "block_index": n, "block_text": ""} for n in self.KINDS]})
        monkeypatch.setattr(plmod, "route_all_sentences", lambda *a, **k: {
            n: {"route": r, "reason": "r", "search_query": "q", "topic": "t", "importance": 5, "beat": "new"} for n, r in self.KINDS.items()})
        monkeypatch.setattr(commons_searcher, "suggest_query", lambda *a, **k: {})
        monkeypatch.setattr(quote_searcher, "run_quote_search_for_selections", lambda *a, **k: {})
        monkeypatch.setattr(commons_searcher, "run_commons_search_for_selections", self.photos)
        monkeypatch.setattr(web_searcher, "download_thumbnail",
                            lambda url, path: bool(Image.effect_noise((1280, 960), 60).convert("RGB").save(path, format="JPEG") or True))
        monkeypatch.setattr(plmod, "generate_all_prompts", prompter.generate_all_prompts)
        monkeypatch.setattr(prompter, "claude_query", self.reply)
        monkeypatch.setattr(verifier, "verify_image", self.look)
        monkeypatch.setattr(photo_card, "ask", lambda client, path, r, *a, **k: self.asked.append(r["no"]) or {
            "rows": [["name", f"{r['no']}つ目の会社"], ["key", "予想が高い"]], "place": "left_bottom", "keep": "top"})
        real = self.generate

        def generate(**kw):
            self.sent += [p["index"] for p in kw["prompts"]]
            return real(**kw)
        monkeypatch.setattr(plmod, "run_parallel_generation", generate)

    def photos(self, client, selections, item_callback=None, **k):
        for s in selections:
            if s["no"] == 4:
                item_callback({"no": 4, "thumb_url": "https://example.org/4.jpg", "source_url": "https://example.org/4", "license": "CC BY 4.0"})
        return {}

    def reply(self, client, query, system, **kw):
        text = "".join(c["text"] for c in query) if isinstance(query, list) else query
        self.at("design")
        nos = dict.fromkeys(re.findall(r"★(\d+)：", text))
        return json.dumps([
            {"no": int(n), "point": "値段", "form": "number", "same_as": None,
             "board": {"kind": "words", "picture": "house", "lines": [f"{n}つ目", "*直した図*"]} if "直す理由" in text else self.BOARDS[n]} if n in self.BOARDS
            else {"no": int(n), "point": "店", "form": "person", "same_as": None, "parts": ["店主"], "image_text": [], "type": "illustration",
                  "character": False, "prompt": f"Scene {n}."} for n in nos], ensure_ascii=False)

    def look(self, client, path, sentence, img_type="diagram", **kw):
        no = int(re.match(r"(\d+)", path.stem).group(1))
        self.reviews.append((no, bool(kw.get("layout"))))
        bad = self.wrong.get(no, 0) >= sum(n == no for n, _ in self.reviews)
        return {"ok": not bad, "verified": True, "reason": "予想と実績が逆" if bad else "", "fix_hint": "Swap." if bad else "", "issue_tags": [],
                "style_ok": True, "style_score": 5}

    def make(self, resume=False, **options):
        self.sent.clear()
        self.reviews.clear()
        self.asked.clear()
        return plmod.SentencePipeline(
            manuscript_text="て" * 200, output_dir=self.dir, provider="gpt-image", openai_key="dummy", route_mode="auto", beat_mode=True,
            coverage_mode="scene", chart_engine="ai", worldview_desc=WORLD, style_lock=True, channel_id="keizai", allow_ai_realphoto=False,
            photo_source="commons_then_quote", web_image_count=30, max_diagrams=300, verify_diagrams=True, style_check=False, limb_check=False,
            resume=resume, **options).run()


@pytest.fixture
def episode(tmp_path, monkeypatch):
    made = Episode(tmp_path, monkeypatch)
    yield made
    job_control.clear(made.dir)


def size(path):
    with Image.open(path) as image:
        return image.size


def test_boards_are_drawn_by_code_and_never_sent_to_the_picture_model(episode):
    manifest = episode.make()
    rows = episode.rows()
    assert not {1, 2, 5} & set(episode.sent) and {3, 6, 24} <= set(episode.sent)
    for no in (1, 2, 5):
        assert (rows[no]["engine"], rows[no]["status"], rows[no]["type"], rows[no]["verify_status"]) == ("render", "ok", "diagram", "pass")
        assert size(episode.dir / "images" / f"{no}.png") == (1920, 1080)
    assert rows[5]["web_fallback"] and manifest["generated"] == len(episode.KINDS) - 1 and manifest["failed"] == 0
    assert manifest["cost_audit"]["ai_image_count"] == len(set(episode.sent)) and manifest["cost_audit"]["rendered_ok_count"] == 3
    assert {(1, False), (2, False), (5, False)} <= set(episode.reviews)  # 見た目の基本（文字の中央など）は、コードの図には聞かない


def test_a_wrong_board_is_designed_again_once_and_drawn_by_code(episode):
    episode.wrong = {1: 1, 2: 9}  # 1 は1回で直る。2 は直しても残る
    episode.make()
    rows = episode.rows()
    assert not {1, 2} & set(episode.sent)
    assert rows[1]["verify_status"] == "pass" and "直した図" in "".join(rows[1]["allowed_terms"]) and rows[1]["verify_fixed"]
    assert rows[2]["verify_status"] == "needs_fix" and rows[2]["verify_reason"].startswith("1回描き直しても残った点")
    kept = {r["no"]: r for r in json.loads((episode.dir / "prompts.json").read_text(encoding="utf-8"))["rows"]}
    assert scene_plan.board_of(kept[1]) == scene_plan.board_of(rows[1])  # 再開と作り直しも、直した設計から
    assert [n for n, _ in episode.reviews].count(2) == 2


def test_a_board_that_fails_to_draw_goes_to_the_picture_model(episode, monkeypatch):
    real = board_draw.draw

    def broken(board, path, **kw):
        if path.stem == "1":
            raise OSError("no font")
        return real(board, path, **kw)
    monkeypatch.setattr(board_draw, "draw", broken)
    episode.make()
    rows = episode.rows()
    assert 1 in episode.sent and rows[1]["engine"] == "ai" and rows[1]["status"] == "ok" and scene_plan.board_of(rows[1]) is None
    assert 2 not in episode.sent and rows[2]["engine"] == "render"


def test_a_resumed_run_keeps_the_boards_and_the_cards(episode, monkeypatch):
    real = plmod.run_parallel_generation

    def stop(**kw):
        job_control.request(episode.dir)
        return [{"index": p["index"], "filename": None, "success": False, "error": "中止しました", "cancelled": True} for p in kw["prompts"]]
    monkeypatch.setattr(plmod, "run_parallel_generation", stop)
    with pytest.raises(job_control.JobCancelled):
        episode.make()
    job_control.clear(episode.dir)
    before = (episode.dir / "images" / "1.png").read_bytes()
    monkeypatch.setattr(plmod, "run_parallel_generation", real)
    episode.calls.clear()
    episode.make(resume=True)
    rows = episode.rows()
    assert not {1, 2, 5} & set(episode.sent) and (episode.dir / "images" / "1.png").read_bytes() == before
    assert [rows[n]["engine"] for n in (1, 2, 5)] == ["render"] * 3 and {1, 2, 5} <= {n for n, _ in episode.reviews}
    episode.make(resume=True)  # もう一度再開しても、見直しの済んだ図と札は、そのまま
    assert not {1, 2, 5} & {n for n, _ in episode.reviews} and not episode.sent and not episode.asked
    assert episode.rows()[1]["engine"] == "render" and episode.rows()[5]["engine"] == "render"


# ---- 写真の札 ----
def test_photos_get_a_card_and_the_plain_photo_stays_as_a_second_candidate(episode):
    episode.make()
    made, images = episode.rows()[4], episode.dir / "images"
    assert episode.asked == [4] and made["filename"] == made["web_local_file"] == "4.jpg" and made["photo_card"]["plain"] == "4_plain.jpg"
    assert size(images / "4.jpg") == (1920, 1080) and size(images / "4_plain.jpg") == (1280, 960) and photo_card.has(made, images)
    assert [(name, label) for name, label, _ in store._originals(made)] == [("4_plain.jpg", "札なしの写真"), ("4.jpg", "生成した素材")]
    assert all(about["license"] == "CC BY 4.0" for *_, about in store._originals(made))
    board = [about for _, _, about in store._originals(episode.rows()[1])]
    assert board[0]["board"]["value"] == "1円" and "board" not in list(store._originals(made))[1][2]
    assert len(list(store._originals({**made, "hand_fixed": True}))) == 1


def test_cards_can_be_switched_off_and_a_failure_keeps_the_photo(episode, monkeypatch):
    monkeypatch.setattr(photo_card, "ask", lambda *a, **k: 1 / 0)
    episode.make()
    assert "photo_card" not in episode.rows()[4] and size(episode.dir / "images" / "4.jpg") == (1280, 960)
    monkeypatch.setenv("PHOTO_CARD", "off")
    assert not photo_card.enabled(WORLD)
    monkeypatch.delenv("PHOTO_CARD")
    assert photo_card.enabled(WORLD) and not photo_card.enabled("ANOTHER WORLD")


def test_card_words_must_be_in_the_script():
    source = "経済学者のエルズバーグ氏は、1961年の論文で示しました。"
    made = photo_card.clean({"info": "1961年の論文", "name": "エルズバーグ氏", "key": "1962年に発見", "place": "middle"}, source)
    assert made == {"rows": [["info", "1961年の論文"], ["name", "エルズバーグ氏"]], "place": "", "keep": "top"}
    assert photo_card.clean({"info": "1961年の論文"}, source) is None and photo_card.clean({"none": True}, source) is None
    assert photo_card.clean({"name": "あ" * 30}, source) is None and photo_card.clean(None, source) is None


@pytest.mark.parametrize("shape, kept", [((1536, 864), (1536, 864)), ((1200, 900), (1920, 1080)), ((900, 1200), (1920, 1080)), ((2400, 800), (1920, 1080))])
def test_the_card_stays_inside_and_leaves_the_mark_alone(tmp_path, shape, kept):
    Image.new("RGB", shape, (90, 120, 90)).save(tmp_path / "1.png")
    photo_card.compose(tmp_path / "1.png", tmp_path / "2.png", {"rows": [["info", "1961年の論文"], ["name", "経済学者エルズバーグ氏"], ["key", "確率が分からない賭け"]],
                                                               "place": "right_bottom", "keep": "top"})
    with Image.open(tmp_path / "2.png") as image:
        assert image.size == kept
        corner = image.crop((round(image.width * 0.8), 0, image.width, round(image.height * 0.12)))
        if shape == (1536, 864):  # 「イメージ」の印の場所には、何も重ねない
            assert corner.getcolors() == [(corner.width * corner.height, (90, 120, 90))]


# ---- 手直し ----
def board_scene():
    made = scene_plan.clean({"no": 1, "point": "平均予想", "form": "number", "board": {**VALUE, "flag": "", "value": "9,352円", "caption": "専門家"}},
                            row(1, "専門家の平均予想は9,352円です。"), "専門家の平均予想は9,352円です。")
    return {"no": 1, "chapter_index": 1, "block_index": 0, "chapter_title": "第1章", "sentence": "専門家の平均予想は9,352円です。",
            "block_text": "", "route": "diagram", "engine": "render", "status": "ok", "display": "image", "filename": "1.png", **made, "type": "diagram"}


def variant(client, d, sent, **data):  # noqa: F811
    sent.clear()
    lib = store.load_library(d)
    answer = client.post("/api/material-jobs/sample/variant", headers={"X-Material-CSRF": "offline-token"}, data={
        "request_id": f"r{lib['revision']}", "no": "1", "revision": lib["revision"], "candidate_id": lib["candidates"]["1"][-1]["id"], **data})
    assert answer.status_code == 200, answer.text
    return store.load_library(d)["candidates"]["1"][-1]


def test_a_board_is_edited_by_rewriting_its_design(studio, sent, monkeypatch):  # noqa: F811
    client, root = studio
    d = job(root, board_scene())
    before, asked = store.load_library(d)["candidates"]["1"][-1], []
    monkeypatch.setattr("subscription_runtime.generate", lambda system, query, **kw: asked.append(query) or (
        json.dumps({"board": {**before["board"], "label": "平均の予想額"}}, ensure_ascii=False), {}))
    made = variant(client, d, sent, kind="edit", instruction="「平均予想」を「平均の予想額」に")
    assert not sent and len(asked) == 1 and "平均の予想額" in asked[0]  # 画像AIは呼ばない
    assert made["board"] == {**before["board"], "label": "平均の予想額"} and made["origin"] == "board" and made["parent_id"] == before["id"]
    assert size(store.safe_path(d, made["filename"])) == (1920, 1080)
    again = variant(client, d, sent, kind="generate", instruction="")  # 「別の案」も、まず設計を変えてコードで
    assert not sent and "別の案" in asked[1] and again["origin"] == "board"


def test_a_request_the_design_cannot_express_goes_to_the_picture_model(studio, sent, monkeypatch):  # noqa: F811
    client, root = studio
    d = job(root, board_scene())
    import edit_brief
    monkeypatch.setattr(edit_brief, "write", lambda *a, **k: "")
    monkeypatch.setattr("subscription_runtime.generate", lambda *a, **k: ('{"board": null}', {}))
    made = variant(client, d, sent, kind="edit", instruction="背景を渋谷の街にして")
    assert len(sent) == 1 and made["origin"] == "ai" and "board" not in made


@pytest.mark.parametrize("reply", ["", "{}", '{"board": {"kind": "mystery"}}', json.dumps({"board": {**VALUE, "value": "99万円"}}, ensure_ascii=False)])
def test_an_answer_that_cannot_be_used_is_not_drawn(reply):
    assert board_edit.revise(board_draw.clean(VALUE)[0], "見出しを短く", sentence="平均予想は4万1807円", generate=lambda *a, **k: (reply, {})) is None


def test_numbers_written_by_the_editor_are_allowed():
    new = {**board_draw.clean(VALUE)[0], "value": "4万2000円"}
    assert board_edit.revise(board_draw.clean(VALUE)[0], "4万2000円に直して", generate=lambda *a, **k: (json.dumps({"board": new}), {}))["value"] == "4万2000円"
