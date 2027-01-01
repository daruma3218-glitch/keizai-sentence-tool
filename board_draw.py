"""数字・段階・式・比べる図を、決まった形と正確な文字でコードが描く（2027-01-01・日本カラクリ経済学）。

「株価予想」で人が最後に選んだ絵86枚のうち、数字・段階・式・対比の絵は、どれも同じ部品でできていた。
見出しの札・黄色い台・紺の見出しの札・上下の矢印・コインの山・目盛りのメーター・旗・先生。画像AIに毎回描かせると、
文字の誤りと形の不ぞろいが出て、人が外で作り直していた。ここでは設計（scene_plan の board）を受け取り、
同じ部品を同じ形で描く。画像代はかからず、文字は渡した字のまま入る。

board は {"kind": 形, ...}。形ごとの項目は GUIDE_JA（設計する AI に渡す説明）と同じ。
文字の中の *…* は強調（赤く、少し大きく）。絵は picture の名前で選ぶ（assets/board_icons/ と、ここで描く物）。
"""
import json
import math
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from image_memory import image_operation

ROOT = Path(__file__).resolve().parent
FONT = ROOT / "assets" / "fonts" / "NotoSansJP-Bold.ttf"
ICONS = ROOT / "assets" / "board_icons"
W, H, S = 1920, 1080, 2  # 2倍の大きさで描いて縮める（線と字の縁をなめらかにする）
AREA = (70, 60, 1850, 960)  # 下は字幕が重なっても読めるように空ける

INK, NAVY, WHITE, CREAM = (26, 26, 26), (31, 58, 107), (255, 255, 255), (255, 248, 232)
YELLOW, GOLD, GOLD_TOP = (255, 217, 77), (252, 203, 84), (255, 229, 150)
PALE, PALE_TOP, FADED = (244, 224, 178), (250, 238, 208), (138, 126, 104)
RED, BLUE, GRAY = (208, 24, 32), (26, 92, 173), (150, 156, 166)
# 段落ごとの地の色（世界観の BACKDROP COLORS と同じ名前。無い名前は順番で選ぶ）
TINTS = {
    "pale slate blue-gray": (207, 218, 230), "warm light beige": (244, 236, 219), "pale sage green": (207, 228, 200),
    "soft butter cream": (253, 243, 214), "pale dusty rose": (248, 219, 223), "light warm gray": (238, 235, 230),
    "pale sky blue": (196, 226, 248),
}
KINDS = ("value", "steps", "change", "cards", "bars", "range", "gauge", "list", "words", "talk")
POSES = {"palm": "professor_palm", "point": "professor_point", "think": "professor_think"}
TONES = {"yellow": GOLD, "navy": NAVY, "red": RED, "blue": BLUE, "gray": GRAY}
JOINS = ("×", "÷", "＋", "−", "＝", "→", "？", "≠", "✕")
FLAGS = {  # 国旗（向きと、色の帯。日本・アメリカ・中国・EU・イギリスは別に描く）
    "flag_de": ("h", ((0, 0, 0), (221, 0, 0), (255, 206, 0))), "flag_fr": ("v", ((0, 38, 84), WHITE, (206, 17, 38))),
    "flag_it": ("v", ((0, 146, 70), WHITE, (206, 43, 55))), "flag_ru": ("h", (WHITE, (0, 57, 166), (213, 43, 30))),
    "flag_nl": ("h", ((174, 28, 40), WHITE, (33, 70, 139))), "flag_at": ("h", ((200, 16, 46), WHITE, (200, 16, 46))),
    "flag_be": ("v", ((0, 0, 0), (253, 218, 36), (239, 51, 64))), "flag_ie": ("v", ((22, 155, 98), WHITE, (255, 136, 62))),
    "flag_pl": ("h", (WHITE, (220, 20, 60))), "flag_ua": ("h", ((0, 87, 183), (255, 215, 0))), "flag_id": ("h", ((206, 17, 38), WHITE)),
}
CROSSES = {  # 横に寄った十字の旗（地・十字・中の細い十字）
    "flag_se": ((0, 106, 167), (254, 204, 2), None), "flag_dk": ((200, 16, 46), WHITE, None), "flag_fi": (WHITE, (0, 47, 108), None),
    "flag_no": ((186, 12, 47), WHITE, (0, 32, 91)),
}
DRAWN = ("meter", "meter_up", "meter_down", "up", "down", "flag_jp", "flag_us", "flag_cn", "flag_eu", "flag_gb", "flag_ch", *FLAGS, *CROSSES)
JA = {  # 設計する AI に見せる名前
    "coins": "コインの山", "coins_many": "たくさんのコインの山", "coins_few": "コイン数枚", "bills": "お札の束", "wallet": "財布", "piggy": "貯金箱",
    "receipt": "レシート", "price_tag": "値札", "bar_chart": "棒グラフ", "line_up": "上がるグラフ", "line_down": "下がるグラフ",
    "office": "会社のビル", "skyscrapers": "ビル群（たくさんの会社）", "factory": "工場", "supermarket": "スーパー", "restaurant": "飲食店", "cafe": "喫茶店",
    "house": "家", "bank": "銀行", "diet": "国会（政府）", "university": "大学", "hospital": "病院", "truck": "トラック",
    "people3": "会社の人3人（専門家・経営者）", "worker_man": "会社員の男性", "worker_woman": "会社員の女性", "shopper": "買い物かごの女性",
    "elderly": "年配の夫婦", "family": "親子3人", "shop_owner": "店主", "student": "学生", "worried": "レシートを見て困る女性",
    "phone_man": "スマホを見る男性", "crowd": "いろいろな人たち", "chef": "料理人",
    "document": "書類・レポート", "newspaper": "新聞", "smartphone": "スマホ", "monitor": "画面", "calendar": "カレンダー", "clock": "時計",
    "magnifier": "虫めがね", "bulb": "電球（気づき）", "scales": "天びん", "basket": "買い物かご", "box": "段ボール箱", "signpost": "分かれ道の標識",
    "rice": "米", "bread": "パン", "coffee": "コーヒー", "burger": "ハンバーガー", "snack": "お菓子の袋", "chip": "半導体", "car": "車",
    "oil": "石油のドラム缶", "power": "電気", "ship": "貨物船", "gift": "プレゼント",
    "vegetables": "野菜", "meat": "肉", "fish": "魚", "milk": "牛乳", "eggs": "卵", "beer": "ビール", "bento": "お弁当", "ramen": "ラーメン",
    "onigiri": "おにぎり", "chocolate": "チョコレート", "sushi": "すし", "tea": "お茶のペットボトル",
    "convenience": "コンビニ", "register": "レジ", "credit_card": "クレジットカード", "gas_pump": "ガソリンの給油機", "train": "電車", "airplane": "飛行機",
    "medicine": "薬", "shopping_bag": "買い物袋", "tshirt": "服", "washer": "洗濯機", "pay_envelope": "給料・手当の封筒", "apartment": "アパート",
    "handshake": "握手（合意・契約）", "pie_chart": "円グラフ", "lock": "鍵（固定・ロック）", "shield": "盾（守る）", "trophy": "トロフィー（勝ち）",
    "megaphone": "メガホン（発表）", "hourglass": "砂時計（期間）", "dice": "サイコロ（運・確率）", "umbrella": "傘（備え）", "robot": "AI・ロボット",
    "stock_board": "株価の電光掲示板", "target": "的（目標）",
    "farmer": "農家", "factory_worker": "工場で働く人", "doctor": "医師", "tourists": "外国人の旅行者", "cashier": "レジの店員", "delivery": "配達の人",
    "thinking_man": "考える男性", "happy_woman": "喜ぶ女性", "surprised_man": "驚く男性", "couple": "若い夫婦", "economist": "研究者・経済学者",
    "politician": "演説する政治家",
    "meter": "倍率のメーター", "meter_up": "上がった倍率のメーター", "meter_down": "下がった倍率のメーター", "up": "上向きの矢印", "down": "下向きの矢印",
    "flag_jp": "日本の旗", "flag_us": "アメリカの旗", "flag_cn": "中国の旗", "flag_eu": "EUの旗", "flag_de": "ドイツの旗", "flag_fr": "フランスの旗",
    "flag_it": "イタリアの旗", "flag_ru": "ロシアの旗", "flag_gb": "イギリスの旗", "flag_ch": "スイスの旗", "flag_nl": "オランダの旗", "flag_at": "オーストリアの旗",
    "flag_be": "ベルギーの旗", "flag_ie": "アイルランドの旗", "flag_pl": "ポーランドの旗", "flag_ua": "ウクライナの旗", "flag_id": "インドネシアの旗",
    "flag_se": "スウェーデンの旗", "flag_dk": "デンマークの旗", "flag_fi": "フィンランドの旗", "flag_no": "ノルウェーの旗",
}


def pictures() -> dict:
    """使える絵の名前 → 日本語。ファイルの無い絵は外す。"""
    return {name: ja for name, ja in JA.items() if name in DRAWN or (ICONS / f"{name}.png").is_file()}


GUIDE_JA = """- value（1つの金額・割合・人数が主役）：{"kind":"value","picture":"snack","caption":"ポテトチップス","flag":"2027年春","label":"1袋の値段","value":"160円","note":"1年で*10円*上がった"}。picture は「誰の・何の数字か」を表す絵で、必ず1つ。note は値の下の小さい1行（2つ目の数字など。無くてよい）。caption は絵の名前（会社名・商品名・人数。見れば分かる時は省く）。flag は対象の時点。
- steps（金額や数が段階で変わる。2〜5段）：{"kind":"steps","title":"1袋の値段が*二度*上がった","steps":[{"value":"150円"},{"value":"160円","why":"原料高"},{"value":"170円","why":"物流費"}],"focus":3}。台の高さは値の順に自動でつく。途中の値も台本にある物は全部書く。focus は今の話の段の番号（振り返りの時は null）。段の時点や名前は "label":"8月"。下がった時は "change":"*20円*値下げ"（台本に差額がある時だけ金額を書く）。3段までの時は、誰の・何の数字かを表す "picture" を必ず1つ足す（"caption" も付けられる）。4段以上では省く。
- change（前→後。金額の無い増減や、物の変化）：{"kind":"change","title":"働く人の*手取り*","before":{"picture":"coins_few","label":"減税前"},"after":{"picture":"coins_many","label":"減税後"},"text":"手元に残るお金が増える","arrow":"up"}。arrow は up・down・right。「少し」「わずか」の変化は、before と after を同じ絵にする（絵の量を変えると、大きく変わったように見える）。
- cards（比べる・式・組み合わせ・順番。2〜4枚）：{"kind":"cards","title":"","cards":[{"head":"時給","picture":"clock"},{"head":"労働時間","picture":"calendar","text":"1か月に*何時間*働くか"},{"head":"給料","picture":"pay_envelope","result":true}],"join":["×","＝"]}。join は札の間の記号（× ÷ ＋ − ＝ → ？ ≠ ✕）で、ただ並べて比べる時は書かない。result は答えの札。札ごとに "value"（数字）、"arrow":"up|down"（増減）、"tone":"yellow|navy"（見出しの色）、"dim":true（もう説明が済んだ札）を付けられる。
- bars（2〜4個の値の大きさを比べる）：{"kind":"bars","title":"国ごとの消費税率","picture":"receipt","bars":[{"label":"日本","value":"10%","tone":"yellow"},{"label":"ドイツ","value":"19%","tone":"navy"}],"diff":"*約2倍*の差"}。棒の長さは値から計算する。picture は「誰の・何の数字か」を表す絵を必ず1つ（caption も付けられる）。diff は台本にある差だけ。
- range（何円から何円まで、という幅）：{"kind":"range","picture":"house","caption":"4人家族","title":"1か月の食費","low":"7万円","high":"9万円"}
- gauge（両端のある目盛りのどこか）：{"kind":"gauge","left":"0%","center":"50%","right":"100%","at":0.7,"value":"70%"}。at は左端が0、右端が1。value は印の上に大きく出す。値の代わりに、"cards" で意味の札を2枚まで置ける：{"head":"片方","arrow":"up","tone":"yellow","text":"高い"}
- list（確かめる項目・理由の一覧。2〜4行）：{"kind":"list","title":"値段が上がる*理由*","items":[{"text":"原料","arrow":"up"},{"text":"人件費","arrow":"up"}]}
- words（言葉・結論・定義が主役）：{"kind":"words","picture":"receipt","lines":["レシートの合計だけでは","*分からない*"]}。lines は1〜3行。打ち消す時は "mark":"✕"。
- talk（先生の問いかけ・心の声・一言）：{"kind":"talk","professor":"think","shape":"thought","lines":["安い店ほど","*得なのか？*"],"picture":"supermarket"}。shape は thought（考え中の雲）か card（板）。まだ分からない考えは「？」で終える。その考えを打ち消す時は "mark":"✕"。
どの kind にも、title（上の見出し）、when（左上の小さな時点の札）、"professor":"palm|point"（端に立つ先生。value・cards・list・words だけ）を足せる。*…* で囲んだ語は赤く大きくなる（1枚に1か所）。"""


# ---------- 設計の形をそろえる ----------
LIMITS = {"title": 24, "when": 16, "caption": 14, "flag": 12, "label": 18, "value": 13, "note": 18, "text": 24, "change": 14, "low": 11, "high": 11, "left": 9,
          "center": 9, "right": 9, "diff": 18, "head": 14, "why": 14, "lines": 16}  # 1つの言葉の長さ（全角の字数）。長いと字が小さくなり、スマホで読めない


def too_long(key, text, limit=0) -> bool:
    return sum(1 if ord(c) > 0x2000 else 0.6 for c in plain(text)) > (limit or LIMITS[key])


def _narrow(board: dict) -> dict:
    """並べる数が多い図は1つの幅が狭いので、札・段・棒の言葉をもっと短くする。"""
    if board["kind"] == "gauge":
        return {"head": 10, "text": 12}
    return {3: {"label": 13, "head": 11}, 4: {"label": 10, "why": 9, "head": 9, "text": 16}}.get(min(4, _count(board)), {})


def _count(board: dict) -> int:
    return max(len(board.get(key) or []) for key in ("steps", "cards", "bars"))


def _text(value, limit=40) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if re.fullmatch(r"「[^「」]*」", text):  # 全体を囲むかっこだけを外す（「上がる」と言った確率 は、そのまま）
        text = text[1:-1].strip()
    if text.count("*") % 2:
        text = text.replace("*", "")
    return text[:limit + text.count("*")]


def plain(text: str) -> str:
    return str(text or "").replace("*", "")


# 矢印と絵の向きが逆だと、上がったのか下がったのか分からない
TURNS = {("bar_chart", "down"): "line_down", ("line_up", "down"): "line_down", ("line_down", "up"): "line_up",
         ("meter", "down"): "meter_down", ("meter_up", "down"): "meter_down", ("meter", "up"): "meter_up", ("meter_down", "up"): "meter_up"}


def _part(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    part = {key: _text(raw.get(key)) for key in ("head", "label", "value", "text", "why", "caption") if _text(raw.get(key))}
    if raw.get("picture") in pictures():
        part["picture"] = raw["picture"]
    if raw.get("arrow") in ("up", "down", "right"):
        part["arrow"] = raw["arrow"]
    if raw.get("tone") in TONES:
        part["tone"] = raw["tone"]
    for flag in ("dim", "result", "big"):
        if raw.get(flag) is True:
            part[flag] = True
    part["picture"] = TURNS.get((part.get("picture"), part.get("arrow")), part.get("picture"))
    if not part["picture"]:
        part.pop("picture")
    return part


def main_picture(text: str) -> str:
    """主役の絵を選べなかった時の、数字の種類に合う絵（文字だけの図にしない）。"""
    for pattern, name in ((r"株|日経平均|TOPIX|高値|安値", "stock_board"), (r"円|ドル|ユーロ|元", "coins"), (r"社|企業", "skyscrapers"), (r"人|世帯", "crowd"), (r"倍", "meter"), (r"年|か月|日", "calendar")):
        if re.search(pattern, plain(text)):
            return name
    return "bar_chart"


def clean(raw, strict=True) -> tuple:
    """AI の書いた board を、描ける形にそろえる。戻り値は (board, 直す理由)。描けない時の board は None。

    strict=False は言い直しの後。絵の名前の間違いや抜けは、合う絵を選んで描く（数・段の数が足りない物は描けない）。
    """
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
        return None, "kind が一覧にありません"
    if not strict:
        raw = dict(raw)
        if raw.get("picture") not in pictures():
            words = [str(raw.get(k) or "") for k in ("value", "label", "low", "title")]
            words += [str(p.get(k) or "") for p in raw.get("bars") or [] if isinstance(p, dict) for k in ("label", "value")]
            raw["picture"] = main_picture(" ".join(words)) if raw["kind"] in ("value", "range", "bars") else None
        for key in ("before", "after"):
            if raw["kind"] == "change" and isinstance(raw.get(key), dict) and raw[key].get("picture") not in pictures():
                raw[key] = {**raw[key], "picture": "coins_few" if key == "before" else "coins"}
    kind = raw["kind"]
    board = {"kind": kind}
    for key in ("title", "when", "caption", "flag", "label", "value", "note", "text", "change", "low", "high", "left", "center", "right", "diff"):
        if _text(raw.get(key)):
            board[key] = _text(raw[key])
    for key, parts in (("change", "steps"), ("diff", "bars")):  # 差の言葉を、段や棒の中に書いてきた時
        inside = [_text(p[key]) for p in raw.get(parts) or [] if isinstance(p, dict) and _text(p.get(key))] if kind == parts and isinstance(raw.get(parts), list) else []
        if inside and not board.get(key):
            board[key] = inside[-1]
    if raw.get("picture"):
        if raw["picture"] not in pictures():
            return None, f"picture「{str(raw['picture'])[:20]}」が一覧にありません"
        board["picture"] = raw["picture"]
    if raw.get("professor") in POSES:
        board["professor"] = raw["professor"]
    if raw.get("arrow") in ("up", "down", "right"):
        board["arrow"] = raw["arrow"]
    if raw.get("mark") in ("✕", "×", "x", "X", "？", "?"):
        board["mark"] = "？" if raw["mark"] in ("？", "?") else "✕"
    if raw.get("frame") in ("block", "card"):
        board["frame"] = raw["frame"]
    if raw.get("bad") == "up":
        board["bad"] = "up"  # 値上げ・増税など、上がると困る話（上向きの矢印を赤にする）
    for key, most in {"steps": 5, "cards": 4, "bars": 4, "items": 4}.items():
        if isinstance(raw.get(key), list):
            wrong = [v["picture"] for v in raw[key] if isinstance(v, dict) and v.get("picture") and v["picture"] not in pictures()]
            if wrong and strict:
                return None, f"picture「{str(wrong[0])[:20]}」が一覧にありません"
            board[key] = [p for p in (_part(v if isinstance(v, dict) else {"text": v}) for v in raw[key]) if p][:most]
    if not board.get("picture") and (kind in ("value", "range", "bars") or strict and kind == "steps" and len(board.get("steps") or []) <= 3):
        return None, "誰の・何の数字かを表す picture が1つ要ります"
    need = {"value": "value", "range": "low", "gauge": "left"}
    if kind in need and not board.get(need[kind]):
        return None, f"{need[kind]} がありません"
    if kind == "range" and not board.get("high"):
        return None, "high がありません"
    listed = {"steps": "steps", "cards": "cards", "bars": "bars", "list": "items"}.get(kind)
    if listed and len(board.get(listed) or []) < 2:
        return None, f"{listed} が2つ以上要ります"
    if kind == "steps":
        if any(number(s.get("value")) is None for s in board["steps"]):
            return None, "steps の value は、どれも数で始まる値にしてください（数で言えない変化は change）"
        focus = raw.get("focus")
        board["focus"] = focus if type(focus) is int and 1 <= focus <= len(board["steps"]) else None
    if kind == "bars" and any(not number(b.get("value")) for b in board["bars"]):
        return None, "bars の value は、どれも0でない数にしてください"
    if kind == "cards":
        joins = [str(j) for j in raw.get("join") or []] if isinstance(raw.get("join"), list) else []
        same = {"=": "＝", "+": "＋", "-": "−", "x": "×", "*": "×", "?": "？", "/": "÷", "❌": "✕", "->": "→"}
        joins = [same.get(j, j) if same.get(j, j) in JOINS else "" for j in joins]
        board["join"] = (joins + [""] * 3)[:len(board["cards"]) - 1]
        empty = [c for c in board["cards"] if not (c.get("picture") or c.get("arrow") or c.get("text") or c.get("value"))]
        if empty and strict:
            return None, "見出しだけの札があります。どの札にも picture・arrow・text・value のどれかを入れてください"
        for c in empty:
            c["text"] = c.pop("head", "")
    if kind == "change":
        for key in ("before", "after"):
            board[key] = _part(raw.get(key))
            if not board[key].get("picture"):
                return None, f"{key} に picture が要ります"
        board.setdefault("arrow", "right")
        pair = [board[key]["picture"] for key in ("before", "after")]
        if re.search("少し|わずか|やや|微[増減]", plain(" ".join(texts(board)))) and all(p.startswith("coins") for p in pair):
            board["before"]["picture"] = board["after"]["picture"] = "coins"  # コインの量を大きく変えると「少し」に見えない
    if kind == "gauge":
        try:
            board["at"] = min(1.0, max(0.0, float(raw.get("at"))))
        except (TypeError, ValueError):
            return None, "at は0〜1の数にしてください"
        if not board.get("right"):
            return None, "right がありません"
        if strict and not board.get("value") and not board.get("cards"):
            return None, "gauge には value（目盛りの値）か cards が要ります"
    if kind in ("value", "range", "bars", "steps") and board.get("picture"):
        board.pop("professor", None)  # 金額の図の絵は、主役の1つだけ
    if kind in ("words", "talk"):
        lines = raw.get("lines") if isinstance(raw.get("lines"), list) else [raw.get("lines")]
        board["lines"] = [t for t in (_text(v, 24) for v in lines) if t][:3]
        if not board["lines"]:
            return None, "lines がありません"
    if kind == "talk":
        board.setdefault("professor", "think")
        board["shape"] = "card" if raw.get("shape") == "card" else "thought"
        if board.get("mark"):
            board.pop("picture", None)  # ✕・？の図は、印と言葉だけにする（絵も入れると、印が言葉に重なる）
    elif board.get("professor") == "think":
        board["professor"] = "point"  # 座って考える先生は、吹き出しの図だけ
    if _count(board) >= 4:
        board.pop("professor", None)  # 4つ並べる図に立たせると、字が小さくなる
    if strict:
        narrow = _narrow(board)
        for key, text, part in _fields(board):
            most = narrow.get(key, LIMITS[key]) if part else LIMITS[key]
            if too_long(key, text, most):
                return None, f"「{plain(text)}」が長すぎます（{key} は{most}字まで）"
    return board, ""


def _fields(board: dict, part=False):
    """(項目の名前, 言葉, 札・段・棒の中の言葉か) を全部。"""
    for key, value in board.items():
        if key == "lines":
            yield from (("lines", line, False) for line in value)
        elif key in LIMITS and isinstance(value, str):
            yield key, value, part
        elif isinstance(value, dict):
            yield from _fields(value, part)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    yield from _fields(item, True)


_UNITS = {"億": 10 ** 8, "兆": 10 ** 12, "万": 10 ** 4, "千": 10 ** 3}
_HALF = str.maketrans("０１２３４５６７８９％．，－", "0123456789%.,-")


def number(text):
    """「6万8000円」→ 68000、「1兆2000億」→ 1.2兆、「−0.20」→ -0.2。数が無ければ None。"""
    t = plain(text).translate(_HALF).replace(",", "").replace("−", "-")
    m = re.search(r"-?\d[\d.]*(?:[億兆万千]\d*[\d.]*)*", t)
    if not m:
        return None
    total, sign, body = 0.0, -1 if m.group().startswith("-") else 1, m.group().lstrip("-")
    try:
        for digits, unit in re.findall(r"(\d+(?:\.\d+)?)([億兆万千]?)", body):
            total += float(digits) * _UNITS.get(unit, 1)
    except ValueError:
        return None
    return sign * total


def texts(board: dict) -> list:
    """図の中に書く言葉（強調の印を外したもの）を、上から順に。"""
    found = []

    def add(value):
        value = plain(value).strip()
        if value and value not in found:
            found.append(value)

    for key in ("when", "title", "caption", "flag", "label", "value", "low", "high", "change", "text", "diff", "left", "center", "right"):
        add(board.get(key))
    for key in ("before", "after"):
        for name in ("label", "value", "text"):
            add((board.get(key) or {}).get(name))
    for key in ("steps", "cards", "bars", "items"):
        for part in board.get(key) or []:
            for name in ("head", "label", "value", "text", "why"):
                add(part.get(name))
    lines = [plain(line) for line in board.get("lines") or []]
    add("".join(lines) if sum(map(len, lines)) <= 40 else " ".join(lines))
    return found


def replace_texts(board: dict, swaps: dict) -> dict:
    """図の中の言葉を差し替えた board。swaps は {前の言葉: 後の言葉}（空なら消す）。"""
    def walk(value):
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return swaps.get(plain(value), value) if isinstance(value, str) else value

    out = walk(board)
    if board.get("lines"):
        whole = "".join(map(plain, board["lines"]))
        if whole in swaps:
            out["lines"] = [swaps[whole]] if swaps[whole] else board["lines"]
    return out


def prompt(board: dict) -> str:
    """同じ図を画像AIに描かせる時の英文（見直しで外れた時の描き直し・別の版）。"""
    names = pictures()

    def part(p):
        bits = [f"「{p[k]}」" for k in ("head", "label", "value", "text", "why") if p.get(k)]
        if p.get("picture"):
            bits.append(f"a simple picture of {names.get(p['picture'], p['picture'])}")
        if p.get("arrow"):
            bits.append(f"a bold {p['arrow']} arrow")
        return " with ".join(bits[:1] + [" and ".join(bits[1:])] if len(bits) > 1 else bits) or "a card"

    kind, say = board["kind"], []
    if kind == "value":
        say.append(f"One large mustard-yellow block showing the main figure 「{board['value']}」 in very large letters")
    elif kind == "steps":
        say.append("A row of mustard-yellow blocks whose heights follow the size of the values, left to right: " + "; ".join(map(part, board["steps"])))
    elif kind == "change":
        say.append(f"On the left, pale: {part(board['before'])}. A bold arrow pointing {board['arrow']} to the right side. On the right, vivid: {part(board['after'])}")
    elif kind == "cards":
        joined = [part(board["cards"][0])]
        for sign, card in zip(board["join"], board["cards"][1:]):
            joined.append((f"then the sign 「{sign}」, then " if sign else "") + part(card))
        say.append("Cards of the same shape side by side: " + "; ".join(joined))
    elif kind == "bars":
        say.append("Vertical bars with heights proportional to the values: " + "; ".join(map(part, board["bars"])))
    elif kind == "range":
        say.append(f"A thick horizontal bar with an end cap at each side, 「{board['low']}」 at the left end and 「{board['high']}」 at the right end")
    elif kind == "gauge":
        say.append(f"A thick horizontal gauge from 「{board['left']}」 to 「{board['right']}」 with a red marker at {round(board['at'] * 100)}% of its length"
                   + (". Above it: " + "; ".join(map(part, board["cards"])) if board.get("cards") else ""))
    elif kind == "list":
        say.append("A clipboard with a check list: " + "; ".join(map(part, board["items"])))
    else:
        where = ("a thought cloud beside the professor" if board.get("shape") == "thought" else "a white card beside the professor"
                 if kind == "talk" else "one large white card")
        say.append(f"In {where}, the words " + " / ".join(f"「{plain(t)}」" for t in board["lines"]))
    if board.get("picture"):
        say.append(f"one picture of {names.get(board['picture'], board['picture'])}" + (f" labeled 「{board['caption']}」" if board.get("caption") else ""))
    for key, where in (("title", "a yellow rounded title label at the top"), ("when", "a small label at the top left"), ("flag", "a red flag"),
                       ("label", "a small heading above the main figure"), ("change", "a red downward arrow label"),
                       ("text", "a short label beside the arrow"), ("diff", "a red note beside the taller bar")):
        if board.get(key):
            say.append(f"{where} with 「{board[key]}」")
    if board.get("mark"):
        say.append(f"a large red 「{board['mark']}」 mark beside the words")
    if board.get("professor"):
        say.append("the professor stands at one side")
    return ". ".join(s.replace("*", "") for s in say) + "."


# ---------- 文字 ----------
@lru_cache(maxsize=256)
def _font(size):
    return ImageFont.truetype(str(FONT), max(8, int(round(size))))


_DIGIT = re.compile(r"[0-9０-９.,．，]")


def _marks(text: str) -> list:
    """「見通しが*一段ずつ*上がった」→ [(字, 強調か)]"""
    out, em = [], False
    for ch in text:
        if ch == "*":
            em = not em
        else:
            out.append((ch, em))
    return out


_TOKEN = re.compile(r"[（(「『]*(?:[0-9０-９.,．，+＋\-−〜~]+(?:[万億兆千]*(?:ポイント|ドル|ユーロ|ウォン|パーセント|キロ|グラム|リットル|メートル|か月|カ月|ヶ月|つ)|[万億兆千円銭倍人社年月日歳個枚本回割分%％]*)(?:[0-9０-９]+[万億兆千円銭倍人社年月日%％]*)*|[ァ-ヴー・]+|[A-Za-z&]+|[一-龥々〆]+|[ぁ-ん]+|.)[ぁ-ん]*[」』）)、。！？!?…%％]*")


def _tokens(chars: list) -> list:
    """折り返してよい所で区切る（数と単位・カタカナ語・漢字とその送り仮名は離さない）。"""
    text, out, at = "".join(c for c, _ in chars), [], 0
    for m in _TOKEN.finditer(text):
        out.append(chars[at:m.end()])
        at = m.end()
    if at < len(chars):
        out.append(chars[at:])
    return [t for t in out if t]


class _Style:
    """字の決まり。big は、数字を大きく・単位を小さく書く（金額の主役）。"""

    def __init__(self, color=INK, em=RED, big=False, em_scale=1.18):
        self.color, self.em, self.big, self.em_scale = color, em, big, em_scale

    def runs(self, chars):
        runs = []
        for ch, em in chars:
            scale = self.em_scale if em else 1.0
            if self.big and not _DIGIT.match(ch):
                scale *= 0.62
            key = (scale, self.em if em else self.color)
            if runs and runs[-1][1] == key:
                runs[-1][0].append(ch)
            else:
                runs.append([[ch], key])
        return [("".join(chars), scale, color) for chars, (scale, color) in runs]


def _width(chars, size, style) -> float:
    return sum(_font(size * scale).getlength(text) for text, scale, _ in style.runs(chars))


def _split(tokens, n) -> list:
    """n 行に、いちばん長い行が短くなるように分ける。"""
    lengths = [sum(1 if ord(c) > 255 else 0.6 for c, _ in t) for t in tokens]
    best = None

    def walk(start, left, lines):
        nonlocal best
        if left == 1:
            sizes = [sum(lengths[a:b]) for a, b in lines + [(start, len(tokens))]]
            score = max(sizes) + 0.05 * (max(sizes) - min(sizes))
            if best is None or score < best[0]:
                best = (score, lines + [(start, len(tokens))])
            return
        for end in range(start + 1, len(tokens) - left + 2):
            walk(end, left - 1, lines + [(start, end)])

    if n > len(tokens):
        return None
    walk(0, n, [])
    return [[c for t in tokens[a:b] for c in t] for a, b in best[1]]


LEADING = 1.24


def _fit(text, width, height, size, style, lines=2, smallest=26) -> tuple:
    """枠に入る一番大きな字と、折り返した行。戻り値は (字の大きさ, 行)。"""
    rows = [_marks(t) for t in text.split("\n") if t.strip()] if "\n" in text else None
    tokens = None if rows else _tokens(_marks(text))
    best = None
    for n in ([len(rows)] if rows else range(1, min(lines, len(tokens)) + 1)):
        split = rows or _split(tokens, n)
        if not split:
            continue
        widest = max(_width(line, 100, style) for line in split) / 100
        fits = min(size, width / max(widest, 0.01), height / (n * LEADING - (LEADING - 1)))
        if best is None or fits > best[0] * 1.18:  # 行を増やすのは、字がはっきり大きくなる時だけ
            best = (fits, split)
    return max(smallest, best[0]), best[1]


# ---------- 描く ----------
class Pen:
    def __init__(self, tint, pattern=0):
        self.im = Image.new("RGB", (W * S, H * S), tint)
        self.d = ImageDraw.Draw(self.im)
        darker = tuple(max(0, c - 13) for c in tint)
        if pattern == 1:  # ノートの罫線
            for y in range(90, H, 84):
                self.d.line([(0, y * S), (W * S, y * S)], fill=darker, width=3 * S)
        elif pattern == 2:  # 点の並び
            for y in range(40, H, 80):
                for x in range(40 + (y // 80 % 2) * 40, W, 80):
                    self.d.ellipse([(x - 6) * S, (y - 6) * S, (x + 6) * S, (y + 6) * S], fill=darker)

    def rect(self, x0, y0, x1, y1, fill=WHITE, r=26, line=7, ink=INK, corners=None):
        self.d.rounded_rectangle([round(v * S) for v in (x0, y0, x1, y1)], radius=round(r * S), fill=fill,
                                 outline=ink if line else None, width=round(line * S), corners=corners)

    def poly(self, points, fill, line=7, ink=INK):
        pts = [(x * S, y * S) for x, y in points]
        self.d.polygon(pts, fill=fill)
        if line:
            self.line(points + points[:1], ink, line)

    def line(self, points, color, width):
        pts = [(x * S, y * S) for x, y in points]
        self.d.line(pts, fill=color, width=round(width * S), joint="curve")
        r = width * S / 2
        for x, y in pts:
            self.d.ellipse([x - r, y - r, x + r, y + r], fill=color)

    def oval(self, x0, y0, x1, y1, fill, line=7, ink=INK):
        self.d.ellipse([round(v * S) for v in (x0, y0, x1, y1)], fill=fill, outline=ink if line else None, width=round(line * S))

    def rows(self, box, rows, size, style, align="center", valign="middle", heavy=True):
        """折り返しの済んだ行を、枠の中に書く。"""
        x0, y0, x1, y1 = box
        step = size * LEADING
        block = size + step * (len(rows) - 1)
        top = {"top": y0, "middle": (y0 + y1 - block) / 2, "bottom": y1 - block}[valign]
        for i, row in enumerate(rows):
            wide = _width(row, size, style)
            x = {"center": (x0 + x1 - wide) / 2, "left": x0, "right": x1 - wide}[align]
            base = top + step * i + size * 0.88
            for text, scale, color in style.runs(row):
                font = _font(size * scale * S)
                self.d.text((x * S, base * S), text, font=font, fill=color, anchor="ls",
                            stroke_width=round(size * scale * S * 0.022) if heavy else 0, stroke_fill=color)
                x += font.getlength(text) / S
        return block

    def text(self, box, text, size, color=INK, em=RED, big=False, lines=2, align="center", valign="middle", heavy=True, em_scale=1.18):
        style = _Style(color, em, big, em_scale)
        size, rows = _fit(text, box[2] - box[0], box[3] - box[1], size, style, lines)
        self.rows(box, rows, size, style, align, valign, heavy)
        return size

    def pill(self, text, x, y, size=52, fill=YELLOW, width=1500, align="center", r=None, em=RED, color=INK, line=6, pad=30):
        """見出しの札。x は align の基準（中央・左端・右端）。戻り値は札の範囲。"""
        style = _Style(color, em, em_scale=1.3)
        size, rows = _fit(text, width - 2 * pad, size * 1.4, size, style, 1)
        wide, high = _width(rows[0], size, style) + 2 * pad, size * 1.62
        left = {"center": x - wide / 2, "left": x, "right": x - wide}[align]
        self.rect(left, y, left + wide, y + high, fill, r=high / 2 if r is None else r, line=line)
        self.rows((left, y, left + wide, y + high), rows, size, style)
        return left, y, left + wide, y + high

    def block(self, x0, y0, x1, y1, pale=False):
        """黄色い台（上の面だけ明るい）。"""
        lip = 20
        self.poly([(x0 + 14, y0), (x1 - 14, y0), (x1, y0 + lip), (x0, y0 + lip)], PALE_TOP if pale else GOLD_TOP)
        self.poly([(x0, y0 + lip), (x1, y0 + lip), (x1, y1), (x0, y1)], PALE if pale else GOLD)

    def arrow(self, x0, y0, x1, y1, way="right", color=BLUE, line=7):
        """枠いっぱいの太い矢印。"""
        w, h = x1 - x0, y1 - y0
        if way in ("up", "down"):
            head = min(h * 0.46, w * 0.62)
            a, b = x0 + w * 0.27, x1 - w * 0.27
            pts = [((x0 + x1) / 2, y0), (x1, y0 + head), (b, y0 + head), (b, y1), (a, y1), (a, y0 + head), (x0, y0 + head)]
            if way == "down":
                pts = [(x, y0 + y1 - y) for x, y in pts]
        else:
            head = min(w * 0.46, h * 0.62)
            a, b = y0 + h * 0.27, y1 - h * 0.27
            pts = [(x1, (y0 + y1) / 2), (x1 - head, y1), (x1 - head, b), (x0, b), (x0, a), (x1 - head, a), (x1 - head, y0)]
        self.poly(pts, color, line)

    def hop(self, x0, y0, x1, y1, color=BLUE, rise=80, thick=22):
        """台から台へ跳ぶ、曲がった矢印。"""
        cx, cy = (x0 + x1) / 2, min(y0, y1) - rise
        path = [((1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x1, (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y1)
                for t in (i / 40 for i in range(41))]
        tip, back = path[-1], path[33]
        angle = math.atan2(tip[1] - back[1], tip[0] - back[0])
        upper, lower = [], []
        for i in range(34):
            (ax, ay), (bx, by) = path[max(0, i - 1)], path[i + 1]
            n = math.atan2(by - ay, bx - ax) + math.pi / 2
            half = thick * (0.32 + 0.18 * i / 33)
            upper.append((path[i][0] + math.cos(n) * half, path[i][1] + math.sin(n) * half))
            lower.append((path[i][0] - math.cos(n) * half, path[i][1] - math.sin(n) * half))
        wing = thick * 1.25
        left = (path[33][0] + math.cos(angle + math.pi / 2) * wing, path[33][1] + math.sin(angle + math.pi / 2) * wing)
        right = (path[33][0] - math.cos(angle + math.pi / 2) * wing, path[33][1] - math.sin(angle + math.pi / 2) * wing)
        self.poly(upper + [left, tip, right] + lower[::-1], color, 5)

    def cross(self, cx, cy, r, color=RED):
        for ink, width in ((INK, r * 0.62), (color, r * 0.62 - 12)):
            self.line([(cx - r, cy - r), (cx + r, cy + r)], ink, width)
            self.line([(cx - r, cy + r), (cx + r, cy - r)], ink, width)

    def flag(self, x, bottom, text, height=260, width=430):
        """台の上に立つ旗。x は棒の位置。"""
        top = bottom - height
        self.rect(x - 9, top, x + 9, bottom, (176, 176, 170), r=4, line=5)
        self.oval(x - 17, top - 26, x + 17, top + 8, GOLD, 5)
        h = 118
        size, rows = _fit(text, width - 60, h * 0.6, 66, _Style(WHITE, WHITE), 1)
        wide = max(220, _width(rows[0], size, _Style(WHITE)) + 70)
        y = top + 12
        pts = ([(x + 9 + wide * i / 20, y + math.sin(i / 20 * math.pi * 2) * -9) for i in range(21)]
               + [(x + 9 + wide - wide * i / 20, y + h + math.sin((20 - i) / 20 * math.pi * 2) * -9) for i in range(21)])
        self.poly(pts, (214, 44, 52), 6)
        self.rows((x + 9, y, x + 9 + wide, y + h), rows, size, _Style(WHITE, WHITE))
        return x + 9 + wide

    def picture(self, name, box, pale=False, valign="middle"):
        """枠に収まる一番大きな絵。戻り値は絵の範囲。"""
        x0, y0, x1, y1 = box
        if name in DRAWN:
            side = min(x1 - x0, y1 - y0)
            wide, high = (min(x1 - x0, (y1 - y0) * 1.5), 0) if name.startswith("flag_") else (side, side)
            high = high or wide / 1.5
            cx, top = (x0 + x1) / 2, {"middle": (y0 + y1 - high) / 2, "bottom": y1 - high, "top": y0}[valign]
            area = (cx - wide / 2, top, cx + wide / 2, top + high)
            _drawn(self, name, area, pale)
            return area
        icon = _icon(name)
        ratio = min((x1 - x0) * S / icon.width, (y1 - y0) * S / icon.height)
        size = max(1, round(icon.width * ratio)), max(1, round(icon.height * ratio))
        with icon.resize(size, Image.Resampling.LANCZOS) as small:
            if pale:
                with Image.new("RGBA", small.size, (*CREAM, 0)) as veil:
                    veil.putalpha(small.getchannel("A").point(lambda a: a * 0.52))
                    small.alpha_composite(veil)
            left = (x0 + x1) / 2 - size[0] / S / 2
            top = {"middle": (y0 + y1) / 2 - size[1] / S / 2, "bottom": y1 - size[1] / S, "top": y0}[valign]
            self.im.paste(small, (round(left * S), round(top * S)), small)
        return left, top, left + size[0] / S, top + size[1] / S


@lru_cache(maxsize=48)
def _icon(name):
    with Image.open(ICONS / f"{name}.png") as image:
        return image.convert("RGBA")


def _drawn(pen, name, area, pale):
    """コードで描く小さな絵（メーター・矢印・国旗）。"""
    x0, y0, x1, y1 = area
    w, h = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if name in ("up", "down"):
        pen.arrow(x0 + w * 0.14, y0, x1 - w * 0.14, y1, name, BLUE if name == "up" else RED)
    elif name.startswith("meter"):
        r = min(w, h) / 2
        pen.oval(cx - r, cy - r, cx + r, cy + r, (166, 170, 178), 6)
        pen.oval(cx - r * 0.84, cy - r * 0.84, cx + r * 0.84, cy + r * 0.84, WHITE, 5)
        for i in range(9):
            a = math.radians(200 - i * 27.5)
            pen.line([(cx + math.cos(a) * r * 0.62, cy - math.sin(a) * r * 0.62), (cx + math.cos(a) * r * 0.74, cy - math.sin(a) * r * 0.74)], INK, max(3, r * 0.035))
        aim = {"meter": 58, "meter_up": 38, "meter_down": 148}[name]
        for angle, color, width in (((58, (196, 199, 205), 0.05),) if name != "meter" else ()) + ((aim, RED, 0.075),):
            a = math.radians(angle)
            pen.line([(cx, cy), (cx + math.cos(a) * r * 0.56, cy - math.sin(a) * r * 0.56)], color, r * width)
        pen.oval(cx - r * 0.11, cy - r * 0.11, cx + r * 0.11, cy + r * 0.11, INK, 0)
        pen.text((cx - r * 0.4, cy + r * 0.2, cx + r * 0.4, cy + r * 0.62), "倍", r * 0.4, lines=1)
    else:
        if name in FLAGS:
            way, bands = FLAGS[name]
            for i, color in enumerate(bands):
                a, b = i / len(bands), (i + 1) / len(bands)
                box = (x0, y0 + h * a, x1, y0 + h * b) if way == "h" else (x0 + w * a, y0, x0 + w * b, y1)
                pen.rect(*box, color, r=0, line=0)
        elif name == "flag_jp":
            pen.rect(x0, y0, x1, y1, WHITE, r=0, line=0)
            pen.oval(cx - h * 0.3, cy - h * 0.3, cx + h * 0.3, cy + h * 0.3, (188, 0, 45), 0)
        elif name == "flag_us":
            for i in range(13):
                pen.rect(x0, y0 + h * i / 13, x1, y0 + h * (i + 1) / 13, WHITE if i % 2 else (178, 34, 52), r=0, line=0)
            pen.rect(x0, y0, x0 + w * 0.4, y0 + h * 7 / 13, (60, 59, 110), r=0, line=0)
            for row in range(9):
                for col in range(6 - row % 2):
                    _star(pen, x0 + w * 0.4 * (col * 2 + 1 + row % 2) / 12, y0 + h * 7 / 13 * (row + 1) / 10, h * 0.027, WHITE)
        elif name in CROSSES:
            ground, cross, thin = CROSSES[name]
            pen.rect(x0, y0, x1, y1, ground, r=0, line=0)
            for color, t in ((cross, 0.25 if thin else 0.2), (thin, 0.125)):
                if color:
                    pen.rect(x0 + w * 0.36 - h * t / 2, y0, x0 + w * 0.36 + h * t / 2, y1, color, r=0, line=0)
                    pen.rect(x0, cy - h * t / 2, x1, cy + h * t / 2, color, r=0, line=0)
        elif name == "flag_ch":
            pen.rect(x0, y0, x1, y1, (218, 41, 28), r=0, line=0)
            pen.rect(cx - h * 0.1, cy - h * 0.32, cx + h * 0.1, cy + h * 0.32, WHITE, r=0, line=0)
            pen.rect(cx - h * 0.32, cy - h * 0.1, cx + h * 0.32, cy + h * 0.1, WHITE, r=0, line=0)
        elif name == "flag_gb":
            navy, red = (1, 33, 105), (200, 16, 46)
            flag = Image.new("RGB", (round(w * S), round(h * S)), navy)  # 斜めの帯がはみ出さないよう、別の紙に描いて貼る
            d, fw, fh = ImageDraw.Draw(flag), w * S, h * S
            for a, c in (((0, 0), (fw, fh)), ((0, fh), (fw, 0))):
                d.line([a, c], fill=WHITE, width=round(fh * 0.22))
                d.line([a, c], fill=red, width=round(fh * 0.075))
            for color, t in ((WHITE, 0.34), (red, 0.2)):
                d.rectangle([fw / 2 - fh * t / 2, 0, fw / 2 + fh * t / 2, fh], fill=color)
                d.rectangle([0, fh / 2 - fh * t / 2, fw, fh / 2 + fh * t / 2], fill=color)
            pen.im.paste(flag, (round(x0 * S), round(y0 * S)))
        elif name == "flag_cn":
            pen.rect(x0, y0, x1, y1, (238, 28, 37), r=0, line=0)
            _star(pen, x0 + w * 5 / 30, y0 + h * 5 / 20, h * 0.15, (255, 255, 0))
            for x, y in ((10, 2), (12, 4), (12, 7), (10, 9)):
                angle = math.atan2(5 - y, 5 - x)
                _star(pen, x0 + w * x / 30, y0 + h * y / 20, h * 0.05, (255, 255, 0), angle)
        else:
            pen.rect(x0, y0, x1, y1, (0, 51, 153), r=0, line=0)
            for i in range(12):
                a = math.radians(i * 30)
                _star(pen, cx + math.sin(a) * h / 3, cy - math.cos(a) * h / 3, h / 18, (255, 204, 0))
        pen.line([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], INK, 6)


def _star(pen, cx, cy, r, color, angle=-math.pi / 2):
    pen.poly([(cx + math.cos(angle + i * math.pi / 5) * r * (0.382 if i % 2 else 1), cy + math.sin(angle + i * math.pi / 5) * r * (0.382 if i % 2 else 1))
              for i in range(10)], color, 0)


def _way(arrow, colors) -> tuple:
    """矢印の色。"""
    return colors.get(arrow, BLUE) if arrow in ("up", "down") else BLUE


def _head(pen, board, area) -> float:
    """上の見出し（黄色い札）と、小さな時点の札。中身を置いてよい上端を返す。"""
    x0, y0, x1, y1 = area
    top = y0
    if board.get("when"):
        box = pen.pill(board["when"], x0, y0, 46, CREAM, (x1 - x0) * (0.44 if board.get("title") else 0.9), "left", r=16, line=5, pad=26)
        top = box[3] + 22
    if board.get("title"):
        if board.get("when") and box[2] < x0 + (x1 - x0) * 0.4:
            box = pen.pill(board["title"], (box[2] + 30 + x1) / 2, y0, 72, width=x1 - box[2] - 30)
        else:
            box = pen.pill(board["title"], (x0 + x1) / 2, top, 78, width=x1 - x0)
        top = max(top, box[3] + 30)
    return top


def _value(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, b, area)
    side = x0 + (x1 - x0) * 0.3
    _captioned(pen, b["picture"], b.get("caption"), (x0, top + 20, side - 20, y1 - 20))
    money = re.search(r"[円ドル元]", b["value"])
    if b.get("frame", "block" if money else "card") == "block":
        high = min(y1 - top, 470)
        by = y1 - high
        if b.get("flag"):
            pen.flag(side + 210, by + 8, b["flag"], min(250, by - y0 - 20))
        pen.block(side + 20, by, x1, y1)
        box = (side + 60, by + 50, x1 - 40, y1 - 30)
    else:
        by = max(top + 10, y0 + 60)
        if b.get("flag"):
            box = pen.pill(b["flag"], (side + 20 + x1) / 2, by, 50, CREAM, x1 - side - 40, r=18)
            by = box[3] + 24
        pen.rect(side + 20, by, x1, y1 - 40, WHITE, 40, 10, NAVY)
        box = (side + 70, by + 36, x1 - 50, y1 - 76)
    label = b.get("label")
    cut = box[1] + (box[3] - box[1]) * (0.32 if label else 0)
    if label:
        pen.text((box[0], box[1], box[2], cut), label, 84, NAVY if b.get("frame") == "card" else INK)
    floor = box[3]
    if b.get("note"):
        floor -= (box[3] - box[1]) * 0.24
        pen.text((box[0], floor, box[2], box[3]), b["note"], 76, INK, RED)
    pen.text((box[0], cut, box[2], floor), b["value"], 380, RED, RED, big=True, lines=1)


def _captioned(pen, name, caption, box, pale=False):
    """絵と、その下の名前の札。"""
    x0, y0, x1, y1 = box
    room = 120 if caption else 0
    if caption and len(plain(caption)) > 8:
        room = 170
    area = pen.picture(name, (x0, y0, x1, y1 - room), pale, "bottom" if caption else "middle")
    if caption:
        top = y1 - room + 14
        style = _Style(INK)
        size, rows = _fit(caption, x1 - x0 - 44, room - 34, 62, style, 2)
        wide = max(_width(r, size, style) for r in rows) + 48
        cx = (x0 + x1) / 2
        high = size * (1 + LEADING * (len(rows) - 1)) + 34
        pen.rect(cx - wide / 2, top, cx + wide / 2, top + high, CREAM, 18, 6)
        pen.rows((cx - wide / 2, top, cx + wide / 2, top + high), rows, size, style)
    return area


def _beside(pen, b, x0, top, x1, y1, share=0.25) -> float:
    """主役の絵を左の列に置き、残りの左端を返す（絵が無ければ、そのまま）。"""
    if not b.get("picture"):
        return x0
    edge = x0 + (x1 - x0) * share
    _captioned(pen, b["picture"], b.get("caption"), (x0, top + 40, edge - 36, y1))
    return edge


def _steps(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, b, area)
    if len(b["steps"]) <= 3:
        x0 = _beside(pen, b, x0, top, x1, y1)
    steps, focus = b["steps"], b["focus"] - 1 if b.get("focus") else None
    values = [number(s["value"]) for s in steps]
    low, high = min(values), max(values)
    gain = b.get("change") if values[-1] >= values[0] else None
    if gain and not steps[-1].get("why"):
        steps, gain = [*steps[:-1], {**steps[-1], "why": gain}], None
    n = len(steps)
    gap = 0 if values == sorted(values) else 44
    wide = (x1 - x0 - gap * (n - 1)) / n
    has_why = any(s.get("why") for s in steps)
    down = b.get("change") and values[-1] < values[0]
    room = y1 - top - (210 if has_why else 110)
    if down:
        room = min(room, y1 - top - 60)
    # 2つの値は、実際の比に近い高さにする（1万800円と1万100円を、半分以下に見せない）。3つ以上は階段に見えるように差をつける
    fair = low / high if high > 0 else 0
    least = min(0.82, max(0.42, fair)) if n == 2 else min(0.55, max(0.42, fair * 0.7))
    tallest, shortest = min(room, 640), max(230, min(room, 640) * least)
    order = sorted(set(values))
    if len(order) == 1:
        heights = [tallest * 0.8] * n
    else:
        even = {v: i / (len(order) - 1) for i, v in enumerate(order)}
        heights = [shortest + (tallest - shortest) * (0.5 * (v - low) / (high - low) + 0.5 * even[v]) for v in values]
    boxes = []
    for i, (s, height) in enumerate(zip(steps, heights)):
        left = x0 + i * (wide + gap)
        pale = focus is not None and i < focus and (focus - i > 1 or n == 2 or bool(b.get("change")))
        pen.block(left, y1 - height, left + wide, y1, pale)
        boxes.append((left, y1 - height, left + wide, y1, pale))
    for i, (s, (bx0, by0, bx1, by1, pale)) in enumerate(zip(steps, boxes)):
        main = focus == i
        inner = (bx0 + 22, by0 + 44, bx1 - 22, min(by1 - 24, by0 + (330 if main else 260)))
        color = FADED if pale else RED if main else INK
        if s.get("label"):
            cut = inner[1] + (inner[3] - inner[1]) * 0.36
            pen.text((inner[0], inner[1], inner[2], cut), s["label"], 62, FADED if pale else INK)
            inner = (inner[0], cut, inner[2], inner[3])
        pen.text(inner, s["value"], 190 if main else 128, color, big=True, lines=1)
        if gain and i == n - 1 and by1 - inner[3] > 90:
            pen.text((inner[0], inner[3], inner[2], min(by1 - 20, inner[3] + 150)), gain, 74, INK, RED)
    for i in range(1, n):
        a, c = boxes[i - 1], boxes[i]
        why = steps[i].get("why")
        if values[i] >= values[i - 1]:
            sx, ex = (a[0] + a[2]) / 2 + (30 if n > 2 else 60), (c[0] + c[2]) / 2 - (30 if n > 2 else 60)
            rise = max(50, min(110, c[1] - top - (90 if why else 10)))
            pen.hop(sx, a[1] - 16, ex, c[1] - 20, colors["up"], rise, 26)
            if why:
                px = min(max((sx + ex) / 2 - 20, x0 + wide * 0.4), x1 - wide * 0.4)
                pen.pill(why, px, max(top, min(a[1], c[1]) - rise * 0.62 - 92), 44, CREAM, wide * 1.25, r=18, line=5, pad=22)
        elif not (down and i == n - 1):
            sx, ex = (a[0] + a[2]) / 2 + 40, (c[0] + c[2]) / 2 - 40
            pen.hop(sx, a[1] - 16, ex, c[1] - 20, colors["down"], 60, 26)
            if why:
                pen.pill(why, (sx + ex) / 2, max(top, a[1] - 150), 44, CREAM, wide * 1.2, r=18, line=5, pad=22)
    if down:
        bx0, by0, bx1 = boxes[-1][:3]
        cx, w = (bx0 + bx1) / 2, min(560, (bx1 - bx0) * 0.86)
        ay = max(top - 10, by0 - 330)
        pen.poly([(cx - w * 0.36, ay), (cx + w * 0.36, ay), (cx + w * 0.36, by0 - 130), (cx + w / 2, by0 - 130), (cx, by0 - 14), (cx - w / 2, by0 - 130), (cx - w * 0.36, by0 - 130)], RED)
        pen.text((cx - w * 0.33, ay + 14, cx + w * 0.33, by0 - 104), b["change"], 92, WHITE, YELLOW, lines=2)


def _change(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, b, area)
    w = x1 - x0
    sides = ((b["before"], x0, x0 + w * 0.36, True), (b["after"], x1 - w * 0.36, x1, False))
    for part, a, c, pale in sides:
        ty = top + 10
        if part.get("label"):
            pen.text((a, ty, c, ty + 100), part["label"], 66, FADED if pale and not part.get("value") else INK)
            ty += 108
        if part.get("value"):
            pen.text((a, ty, c, ty + 150), part["value"], 128, INK if pale else RED, big=True, lines=1)
            ty += 160
        shrink = 0.14 if pale and b["arrow"] == "up" or not pale and b["arrow"] == "down" else 0
        inset = (c - a) * shrink / 2
        pen.picture(part["picture"], (a + inset, ty + (y1 - ty) * shrink, c - inset, y1 - 20), pale and not part.get("value"), "bottom")
    mid0, mid1 = x0 + w * 0.385, x1 - w * 0.385
    cy = top + (y1 - top) * 0.6
    color = _way(b["arrow"], colors)
    if b.get("text"):
        pen.text((mid0 - 40, cy - 250, mid1 + 40, cy - 90), b["text"], 104, color, RED)
    if b["arrow"] == "right":
        pen.arrow(mid0, cy - 70, mid1, cy + 70, "right", color)
    else:
        rise = 80 if b["arrow"] == "up" else -80
        _tilted(pen, mid0, cy + rise * 0.6, mid1, cy - rise * 0.6, color)


def _tilted(pen, x0, y0, x1, y1, color, thick=58):
    """斜めの太い矢印。"""
    angle = math.atan2(y1 - y0, x1 - x0)
    ux, uy, nx, ny = math.cos(angle), math.sin(angle), -math.sin(angle), math.cos(angle)
    head = 110
    bx, by = x1 - ux * head, y1 - uy * head
    half = thick / 2
    pen.poly([(x0 + nx * half, y0 + ny * half), (bx + nx * half, by + ny * half), (bx + nx * half * 2.2, by + ny * half * 2.2), (x1, y1),
              (bx - nx * half * 2.2, by - ny * half * 2.2), (bx - nx * half, by - ny * half), (x0 - nx * half, y0 - ny * half)], color)


def _cards(pen, b, area, colors, key):
    figure = 0.3 if any(c.get("text") and c.get("value") for c in b["cards"]) else 0.38  # 札の数字の大きさをそろえる
    x0, y0, x1, y1 = area
    top = _head(pen, b, area)
    cards, joins = b["cards"], b["join"]
    weight = [1.18 if c.get("result") else 0.9 if c.get("dim") else 1.0 for c in cards]
    gaps = [120 if j else 44 for j in joins]
    unit = (x1 - x0 - sum(gaps)) / sum(weight)
    full = min(y1 - top, 800)
    cx = x0
    mid = (top + y1) / 2
    apart = len({c.get("tone") for c in cards if c.get("arrow")}) > 1  # 予想＝黄・実際＝紺のように、札で色を分けた図
    for i, card in enumerate(cards):
        wide = unit * weight[i]
        high = full * (1 if card.get("result") or not any(c.get("result") for c in cards) else 0.86)
        _card(pen, card, (cx, mid - high / 2, cx + wide, mid + high / 2), colors, apart, figure)
        cx += wide
        if i < len(joins):
            if joins[i]:
                _join(pen, joins[i], cx + gaps[i] / 2, mid, colors)
            cx += gaps[i]


def _join(pen, sign, cx, cy, colors):
    if sign == "→":
        pen.arrow(cx - 54, cy - 52, cx + 54, cy + 52, "right", colors["up"])
    elif sign in ("？", "✕"):
        pen.line([(cx - 66, cy), (cx + 66, cy)], NAVY, 16)
        pen.oval(cx - 62, cy - 62, cx + 62, cy + 62, WHITE, 8)
        if sign == "？":
            pen.text((cx - 50, cy - 48, cx + 50, cy + 48), "？", 92, NAVY, lines=1)
        else:
            pen.cross(cx, cy, 28)
    elif sign == "×":
        for a, c in ((-1, 1), (1, -1)):
            pen.line([(cx - 34, cy - 34 * a), (cx + 34, cy - 34 * c)], INK, 20)
    elif sign == "÷":
        pen.line([(cx - 40, cy), (cx + 40, cy)], INK, 18)
        for dy in (-34, 34):
            pen.oval(cx - 11, cy + dy - 11, cx + 11, cy + dy + 11, INK, 0)
    else:
        for dy in {"＝": (-20, 20), "≠": (-20, 20), "＋": (0,), "−": (0,)}[sign]:
            pen.line([(cx - 40, cy + dy), (cx + 40, cy + dy)], INK, 18)
        if sign == "＋":
            pen.line([(cx, cy - 40), (cx, cy + 40)], INK, 18)
        if sign == "≠":
            pen.line([(cx + 26, cy - 48), (cx - 26, cy + 48)], RED, 16)


def _card(pen, c, box, colors, apart=False, figure=0.38):
    x0, y0, x1, y1 = box
    dim = c.get("dim")
    tone = c.get("tone")
    shaft = tone if apart else None
    pen.rect(x0, y0, x1, y1, CREAM, 30, 8)
    top = y0
    if c.get("head"):
        head = min(178, (y1 - y0) * 0.27)
        fill = YELLOW if c.get("result") or tone == "yellow" else (92, 110, 146) if dim else NAVY
        pen.rect(x0, y0, x1, y0 + head, fill, 30, 8, corners=(True, True, False, False))
        pen.text((x0 + 26, y0 + 14, x1 - 26, y0 + head - 14), c["head"], 84, INK if fill == YELLOW else WHITE, RED if fill == YELLOW else YELLOW)
        top = y0 + head
    text, value, picture, arrow = c.get("text"), c.get("value"), c.get("picture"), c.get("arrow")
    foot = y1 - 26
    room, drawn = foot - top, picture or arrow
    figure = room * (figure if drawn else 0.9)
    if text and not drawn and not value:
        pen.text((x0 + 28, top + 20, x1 - 28, foot), text, 110, INK, RED)
    elif text:
        row = len(plain(text)) * 46 <= x1 - x0 - 56  # 1行に収まる長さ
        high = min(room * (0.2 if row else 0.28) if drawn and value else room * 0.34, 130 if row else 190)
        pen.text((x0 + 28, foot - high, x1 - 28, foot), text, 76,
                 colors[arrow] if arrow in ("up", "down") and not picture else INK, RED, lines=1 if row else 2)
        foot -= high + 10
    if value:
        high = min(figure, foot - top)
        pen.text((x0 + 24, foot - high, x1 - 24, foot), value, 170, RED if not dim else FADED, big=True, lines=1)
        foot -= high + 6
    area = (x0 + 36, top + 22, x1 - 36, foot - 6)
    if picture and arrow and x1 - x0 < 480:
        split = area[1] + (area[3] - area[1]) * 0.58
        pen.picture(picture, (x0 + 30, area[1], x1 - 30, split), dim)
        _arrow_in(pen, (area[0], split + 16, area[2], area[3]), arrow, colors, shaft, 0.96)
    elif picture and arrow:
        split = area[0] + (area[2] - area[0]) * 0.62
        pen.picture(picture, (area[0], area[1], split, area[3]), dim)
        _arrow_in(pen, (split + 14, area[1], area[2], area[3]), arrow, colors, shaft, 0.8)
    elif picture:
        pen.picture(picture, area, dim)
    elif arrow:
        _arrow_in(pen, area, arrow, colors, shaft, 0.94)


def _arrow_in(pen, box, arrow, colors, tone, scale):
    x0, y0, x1, y1 = box
    color = TONES[tone] if tone else _way(arrow, colors)
    high = (y1 - y0) * scale
    wide = min(x1 - x0, high * 0.72)
    if arrow == "right":
        wide, high = min(x1 - x0, 300), min(high, 190)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    pen.arrow(cx - wide / 2, cy - high / 2, cx + wide / 2, cy + high / 2, arrow, color)


def _bars(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, b, area)
    bars = b["bars"]
    if not b.get("diff"):
        x0 = _beside(pen, b, x0, top, x1, y1, 0.27 if len(bars) <= 2 else 0.22)
    values = [abs(number(p["value"])) for p in bars]
    n, most = len(bars), max(values)
    right = x1 - ((x1 - x0) * 0.28 if b.get("diff") else 0)
    gap = 46 if n > 2 else 40
    wide = min(580, (right - x0 - gap * (n + 1)) / n)
    left = x0 + (right - x0 - wide * n - gap * (n - 1)) / 2
    base = y1 - 20
    room = base - top - 30
    boxes = []
    for i, (p, v) in enumerate(zip(bars, values)):
        a = left + i * (wide + gap)
        high = max(14, room * v / most)
        fill = TONES[p.get("tone") or ("yellow" if i == 0 else "navy")]
        boxes.append((a, base - high, a + wide, base, fill))
        pen.rect(a, base - high, a + wide, base, fill, 0, 8)
    pen.line([(x0, base), (right, base)], INK, 9)
    gap_box = None
    if b.get("diff") and n >= 2:
        order = sorted(range(n), key=lambda i: values[i])
        small, tall = boxes[order[-2]], boxes[order[-1]]
        gap_box = (order[-1], small[1])
        pen.rect(tall[0], tall[1], tall[2], small[1], RED, 0, 8)
        last = tall[2] >= boxes[-1][2] - 1  # いちばん高い棒が右端なら、差はその横に。そうでなければ、右に幅の印を出して書く
        side = tall[2] if last else boxes[-1][2] + 44
        cy = (tall[1] + small[1]) / 2
        for level in ([small[1]] if last else [tall[1], small[1]]):
            a, c = min(small[0], tall[0]) if level == small[1] else tall[2], max(small[2], tall[2]) if last else side + 30
            for i in range(16):
                x = a + (c - a) * i / 16
                pen.line([(x, level), (x + (c - a) / 36, level)], INK, 5)
        if last:
            pen.poly([(side + 24, cy), (side + 64, cy - 32), (side + 64, cy + 32)], RED, 0)
        else:
            pen.line([(side, tall[1] + 8), (side, small[1] - 8)], RED, 14)
        under = max(top, cy - 150) + 300
        pen.text((side + 78 if last else side + 36, max(top, cy - 150), x1, under), b["diff"], 96, INK, RED, lines=3, align="left", em_scale=1.2)
        if b.get("picture") and y1 - under > 260:
            _captioned(pen, b["picture"], b.get("caption"), (max(right + 30, side + 78), under + 40, x1, y1 - 12))
    for i, (p, (a, by, c, d, fill)) in enumerate(zip(bars, boxes)):
        start = by + 36
        if gap_box and i == gap_box[0]:
            if d - gap_box[1] > 250:
                start = gap_box[1] + 36  # 差の赤い所を避けて書く
            else:
                fill = RED  # 下に書く所が無い時は、赤い所の中に白い字で書く
        inside = d - by > 250
        ink = WHITE if fill in (NAVY, RED, BLUE) and inside else INK
        if inside:
            tall_enough = d - start > 340
            cut = start + (130 if tall_enough else 92)
            pen.text((a + 20, start, c - 20, cut), p.get("label") or "", 74 if tall_enough else 60, ink) if p.get("label") else None
            pen.text((a + 20, cut + 6, c - 20, cut + (166 if tall_enough else 114)), p["value"], 146 if tall_enough else 104, ink, big=True, lines=1)
        else:
            pen.text((a - 20, by - 196, c + 20, by - 112), p.get("label") or "", 58, INK) if p.get("label") else None
            pen.text((a - 20, by - 112, c + 20, by - 14), p["value"], 96, INK, big=True, lines=1)


def _range(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, {k: v for k, v in b.items() if k != "title"}, area)
    side = x0 + (x1 - x0) * 0.3
    _captioned(pen, b["picture"], b.get("caption"), (x0, top + 60, side - 30, y1 - 60))
    pen.arrow(side - 10, (top + y1) / 2 - 56, side + 100, (top + y1) / 2 + 56, "right", colors["up"])
    a, c = side + 210, x1 - 150
    cy = (top + y1) / 2
    if b.get("title") or b.get("label"):
        pen.pill(b.get("title") or b["label"], (a + c) / 2, cy - 290, 84, width=x1 - side - 60)
    pen.rect(a, cy - 54, c, cy + 54, GOLD, 0, 9)
    for x, text in ((a, b["low"]), (c, b["high"])):
        pen.line([(x, cy - 88), (x, cy + 88)], INK, 18)
        style = _Style(RED, RED, big=True)
        size, rows = _fit(text, 500, 170, 140, style, 1)
        wide = _width(rows[0], size, style) + 60
        left = min(max(x - wide / 2, side + 40), x1 - wide)
        pen.rect(left, cy + 122, left + wide, cy + 302, CREAM, 22, 7)
        pen.rows((left, cy + 122, left + wide, cy + 302), rows, size, style)


def _gauge(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, b, area)
    cards = (b.get("cards") or [])[:2]
    y = y1 - 190 if cards else y1 - 260
    a, c = x0 + 40, x1 - 40
    pen.rect(a, y - 48, c, y + 48, GOLD, 40, 9)
    middle = (a + c) / 2
    pen.rect(a, y - 48, middle, y + 48, NAVY, 40, 9, corners=(True, False, False, True))
    pen.line([(middle, y - 70), (middle, y + 62)], INK, 9)
    at = a + 48 + (c - a - 96) * b["at"]
    pen.poly([(at - 46, y - 142), (at + 46, y - 142), (at, y - 62)], RED)
    if b.get("value") and not cards:
        half = 420
        cx = min(max(at, x0 + half), x1 - half)
        pen.text((cx - half, top, cx + half, y - 160), b["value"], 300, RED, RED, big=True, lines=1, valign="bottom")
    for x, text, near in ((a + 70, b["left"], b["at"] < 0.08), (middle, b.get("center"), 0.47 < b["at"] < 0.53), (c - 70, b["right"], b["at"] > 0.92)):
        if text:
            pen.text((x - 170, y + 62, x + 170, y + 190), text, 108 if near else 76, RED if near else INK, lines=1)
    if cards:
        high = y - 190 - top
        wide = min(520, (c - a) / 2.3)
        start = (a + c) / 2 - (wide * len(cards) + 40 * (len(cards) - 1)) / 2
        for i, card in enumerate(cards):
            left = start + i * (wide + 40)
            pen.rect(left, top, left + wide, top + high, WHITE, 26, 8)
            head = high * 0.26 if card.get("head") else 0
            if head:
                pen.text((left + 16, top + 12, left + wide - 16, top + head), card["head"], 72)
            foot = high * 0.28 if card.get("text") else 0
            if foot:
                pen.text((left + 16, top + high - foot, left + wide - 16, top + high - 14), card["text"], 76, INK)
            _arrow_in(pen, (left + 60, top + head + 14, left + wide - 60, top + high - foot - 12), card.get("arrow", "up"), colors, card.get("tone"), 0.96)


def _list(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, {k: v for k, v in b.items() if k != "title"}, area)
    wide = min(x1 - x0, 1240)
    a = (x0 + x1 - wide) / 2
    c = a + wide
    pen.rect(a, top + 40, c, y1, (176, 122, 74), 30, 9)
    pen.rect(a + 34, top + 84, c - 34, y1 - 34, WHITE, 12, 6)
    pen.rect((a + c) / 2 - 120, top + 6, (a + c) / 2 + 120, top + 92, (150, 154, 160), 22, 7)
    y = top + 116
    if b.get("title"):
        pen.text((a + 80, y, c - 80, y + 128), b["title"], 98, NAVY, RED, lines=1)
        y += 142
    items = b["items"]
    step = (y1 - 54 - y) / len(items)
    for i, item in enumerate(items):
        cy = y + step * (i + 0.5)
        if i:
            pen.line([(a + 80, y + step * i), (c - 80, y + step * i)], (205, 208, 214), 5)
        box = min(74, step * 0.5)
        pen.rect(a + 88, cy - box / 2, a + 88 + box, cy + box / 2, WHITE, 8, 7)
        pen.line([(a + 88 + box * 0.2, cy), (a + 88 + box * 0.44, cy + box * 0.26), (a + 88 + box * 0.94, cy - box * 0.42)], NAVY, 13)
        arrow = item.get("arrow")
        text = item.get("text") or item.get("label") or item.get("head") or ""
        pen.text((a + 120 + box, cy - step * 0.42, c - (240 if arrow else 80), cy + step * 0.42), text, 88, align="left", lines=2)
        if arrow:
            high = min(118, step * 0.8)
            pen.arrow(c - 200, cy - high / 2, c - 200 + (high if arrow == "right" else high * 0.8), cy + high / 2, arrow, _way(arrow, colors))


def _lines(pen, lines, box, size, color=INK, mark=None):
    """同じ枠に、1〜3行を大きく書く。強調の行は赤く大きく。"""
    x0, y0, x1, y1 = box
    room = 190 if mark else 0
    styles = [_Style(color, RED, em_scale=1.0) for _ in lines]
    weights = [1.32 if t.startswith("*") and t.endswith("*") else 1.0 for t in lines]
    base = size
    for t, w, style in zip(lines, weights, styles):
        unit = _width(_marks(t), 100, style) / 100
        base = min(base, (x1 - x0 - room) / max(0.1, unit * w))
    base = min(base, (y1 - y0) / (sum(weights) * 1.2))
    y = (y0 + y1 - base * sum(weights) * 1.2) / 2
    for t, w, style in zip(lines, weights, styles):
        high = base * w * 1.2
        pen.rows((x0, y, x1 - room, y + high), [_marks(t)], base * w, style)
        y += high
    if mark == "✕":
        pen.cross(x1 - room / 2 + 10, (y0 + y1) / 2, 58)
    elif mark:
        pen.text((x1 - room, (y0 + y1) / 2 - 110, x1, (y0 + y1) / 2 + 110), "？", 200, RED, lines=1)


def _words(pen, b, area, colors, key):
    x0, y0, x1, y1 = area
    top = _head(pen, b, area)
    pen.rect(x0, top + 6, x1, y1 - 30, WHITE, 44, 11, NAVY)
    box = [x0 + 60, top + 50, x1 - 60, y1 - 74]
    if b.get("picture"):
        if len(b["lines"]) >= 2 and (x1 - x0) < 1400:
            cut = box[1] + (box[3] - box[1]) * 0.42
            pen.picture(b["picture"], (box[0], box[1], box[2], cut - 16))
            box[1] = cut
        else:
            cut = box[0] + (box[2] - box[0]) * 0.27
            pen.picture(b["picture"], (box[0], box[1], cut, box[3]))
            box[0] = cut + 46
    _lines(pen, b["lines"], box, 190, INK, b.get("mark"))


def _talk(pen, b, area, colors, key):
    """先生の胸から上を大きく。言葉は、反対側の雲か板に。"""
    left = b["professor"] in ("palm", "think") if key % 2 else b["professor"] == "palm"
    icon = _icon(POSES[b["professor"]])
    high = 1010
    crop = icon.crop((0, 0, icon.width, round(icon.height * (0.56 if b["professor"] != "think" else 0.6))))
    mirror = {"palm": not left, "point": left, "think": left}[b["professor"]]  # 手や体が言葉の方を向くように
    if mirror:
        crop = crop.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    ratio = high * S / crop.height
    if crop.width * ratio > 860 * S:
        ratio = 860 * S / crop.width
    with crop.resize((round(crop.width * ratio), round(crop.height * ratio)), Image.Resampling.LANCZOS) as big:
        w = big.width / S
        px = 30 if left else W - 30 - w
        pen.im.paste(big, (round(px * S), H * S - big.height), big)
    x0, x1 = (px + w + 34, W - 64) if left else (64, px - 34)
    y0, y1 = 90, 800
    if b["shape"] == "card":
        pen.rect(x0, y0 + 40, x1, y1, WHITE, 44, 11, NAVY)
        box = [x0 + 52, y0 + 84, x1 - 52, y1 - 44]
    else:
        _cloud(pen, x0, y0, x1, y1, (px + w * 0.2, 470) if left else (px + w * 0.1, 470), left)
        box = [x0 + 90, y0 + 90, x1 - 90, y1 - 80]
    middle, high = (box[0] + box[2]) / 2, box[3] - box[1]
    if b.get("picture") and b["shape"] == "card":
        cut = box[1] + high * 0.5
        pen.picture(b["picture"], (box[0], cut + 20, box[2], box[3]))
        box[3] = cut
    elif b.get("picture"):
        pen.picture(b["picture"], (middle - 190, box[1] - 30, middle + 190, box[1] + high * 0.34))
        box[1] += high * 0.38
        box[3] -= 40
    elif b.get("mark"):
        box[3] -= high * 0.36
        at = box[3] + high * 0.17
        if b["mark"] == "✕":
            pen.cross(middle, at, 78)
        else:
            pen.text((middle - 120, at - 120, middle + 120, at + 120), "？", 230, RED, lines=1)
    _lines(pen, b["lines"], box, 168, INK, None)


def _cloud(pen, x0, y0, x1, y1, toward, left):
    """考えている時の雲。ふくらみを並べ、縁を先に、白を後に描く。"""
    cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    n = 12
    puffs = []
    for i in range(n):
        a = 2 * math.pi * i / n + 0.2
        r = min(rx, ry) * (0.40 if i % 2 else 0.34)
        puffs.append((cx + math.cos(a) * (rx - r), cy + math.sin(a) * (ry - r), r))
    for grow, color in ((8, INK), (0, WHITE)):
        for x, y, r in puffs:
            pen.oval(x - r - grow, y - r - grow, x + r + grow, y + r + grow, color, 0)
        pen.oval(cx - rx * 0.86 - grow, cy - ry * 0.82 - grow, cx + rx * 0.86 + grow, cy + ry * 0.82 + grow, color, 0)
    edge = x0 if left else x1
    step = -1 if left else 1
    for dx, dy, r in ((10, 250, 30), (56, 300, 20)):
        pen.oval(edge + step * dx - r, cy + dy - r, edge + step * dx + r, cy + dy + r, WHITE, 7)


DRAW = {"value": _value, "steps": _steps, "change": _change, "cards": _cards, "bars": _bars, "range": _range, "gauge": _gauge, "list": _list,
        "words": _words, "talk": _talk}


def tint_for(lock_text: str, key: int) -> tuple:
    """段落の地の色。世界観の設定文の BACKDROP COLORS と同じ順番で選ぶ（同じ段落のイラストと色がそろう）。"""
    m = re.search(r"^BACKDROP COLORS:\s*(.+)$", lock_text or "", re.MULTILINE)
    names = [n.strip() for n in m.group(1).split("|") if n.strip()] if m else []
    known = [TINTS[n] for n in names if n in TINTS] or list(TINTS.values())
    return known[key % len(known)]


@image_operation
def draw(board: dict, path, tint=None, key: int = 0) -> None:
    """board を 1920×1080 の PNG に描く。key は背景の模様と左右の向きを場面ごとに変える番号。"""
    from image_files import save_png_atomic
    colors = {"up": RED, "down": BLUE} if board.get("bad") == "up" else {"up": BLUE, "down": RED}
    pen = Pen(tint or list(TINTS.values())[key % len(TINTS)], (0, 0, 1, 0, 2, 0)[key % 6])
    area = list(AREA)
    pose = board.get("professor")
    if pose and board["kind"] != "talk":
        right = pose == "palm" and key % 2 == 1 or pose != "palm"
        icon = _icon(POSES[pose])
        high = 860
        wide = icon.width * high / icon.height
        flip = right if pose != "point" else not right
        if flip:
            icon = icon.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        with icon.resize((round(wide * S), round(high * S)), Image.Resampling.LANCZOS) as figure:
            x = W - 40 - wide if right else 40
            pen.im.paste(figure, (round(x * S), round((H - 60 - high) * S)), figure)
        area[2 if right else 0] = x - 30 if right else x + wide + 30
    DRAW[board["kind"]](pen, board, tuple(area), colors, key)
    with pen.im.resize((W, H), Image.Resampling.LANCZOS) as done:
        save_png_atomic(done, path)
    pen.im.close()


if __name__ == "__main__":  # python board_draw.py boards.json 出力フォルダ … 形を目で確かめる
    import sys
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for i, raw in enumerate(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))):
        board, why = clean(raw)
        if board:
            draw(board, out / f"{i + 1:02}_{board['kind']}.png", key=i)
        print(i + 1, raw.get("kind"), why or "ok")
