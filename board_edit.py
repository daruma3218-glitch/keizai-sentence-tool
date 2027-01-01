"""コードで描いた図（board_draw）の手直しを、図の設計の書き直しで行う（2027-01-01・カラクリだけ）。

画像AIに直させると、正確だった文字や形が崩れ、続きの場面とそろわなくなる。依頼に合わせて設計（board）だけを書き直し、
コードが描き直す。頼んでいない所は1字も変わらず、画像代もかからない。
設計では表せない依頼（一覧に無い物を描く・人物の動き・背景の場所など）は None を返し、これまでどおり画像AIが直す。
契約の枠の中の AI だけを使う。BOARD_DRAW=off の時は使わない。
"""
import json
import logging

import board_draw
import scene_plan
from edit_brief import PATIENCE, TIMEOUT, within

MODEL = ("claude-opus-5-6", "high")
ANOTHER = "前の図とは違う見せ方にした別の案を作る。kind か主役の絵（picture）を変え、伝える内容と数字は同じにする。"

SYSTEM = "あなたは、動画の図の設計を直す係です。JSON オブジェクトだけを返します。ほかの操作はしません。"

PROMPT = """日本語の解説動画で、ナレーションに合わせて数秒だけ出す図です。図は、次の形の設計（board）から、コードが正確な文字で描きます。編集者の依頼どおりに、設計を直してください。

前の文: {before}
★この場面の文: {sentence}
次の文: {after}

いまの設計:
{board}

編集者の依頼:
{instruction}

【決まり】
- 依頼された所だけを直す。ほかの言葉・数字・絵・並び・色は、1字も変えずにそのまま写す。
- 依頼に「」で書かれた言葉は、1字も変えない。数字と名前は、台本・いまの設計・依頼にある物だけを使う。
- 依頼の狙いが、別の kind に替えれば伝わる時は、替えてよい。
- 使える形と絵では依頼どおりにできない時（一覧に無い物を描く、人物の表情や動作、背景の場所、字の大きさや位置の細かい指定など）は、無理に近い物で代えず {{"board": null}} を返す。

【board の形】
{guide}
【picture に使える名前】
{names}

{{"board": {{…}}}} の形の JSON だけを返す。"""


def enabled(style_lock_text) -> bool:
    return scene_plan.enabled(style_lock_text) and scene_plan.boards_on()


def revise(board: dict, instruction: str, *, sentence="", before="", after="", channel="", job_id="", generate=None):
    """依頼に合わせて書き直した board。設計では表せない依頼・使えない答え・時間切れの時は None。"""
    from utils import parse_json_object
    instruction = str(instruction or "").strip()
    if not instruction or not isinstance(board, dict):
        return None
    if generate is None:
        import subscription_runtime
        generate = subscription_runtime.generate
    shown = json.dumps(board, ensure_ascii=False)
    try:
        query = PROMPT.format(before=str(before or "")[:400] or "（なし）", sentence=str(sentence or "")[:600] or "（なし）",
                              after=str(after or "")[:400] or "（なし）", board=shown, instruction=instruction[:2400], guide=board_draw.GUIDE_JA,
                              names="、".join(f"{name}＝{ja}" for name, ja in board_draw.pictures().items()))
        answer = within(PATIENCE, lambda: generate(SYSTEM, query, model=MODEL[0], effort=MODEL[1], tool="sentence", channel=channel,
                                                   label="図の手直し", job_id=job_id, timeout=TIMEOUT, max_tokens=2000, notify=False))
        made = (parse_json_object(answer[0]) or {}).get("board") if answer else None
        if not isinstance(made, dict):
            return None
        new, _ = board_draw.clean(made, strict=False)
        source = "\n".join([before or "", sentence or "", after or "", instruction, *board_draw.texts(board)])
        if not new or new == board or any(scene_plan.not_in_script(t, source) for t in board_draw.texts(new) if t not in scene_plan._ENDS):
            return None
        return new
    except Exception as exc:
        logging.warning("A board was not revised: %s", str(getattr(exc, "reason", "") or type(exc).__name__)[:40])
        return None


def draw(board: dict, path, row: dict, style_lock_text: str) -> None:
    """その場面の背景の色と向きで描く（最初に描いた時と同じ）。"""
    from generator import backdrop_key
    no = int(row.get("no") or 0)
    board_draw.draw(board, path, tint=board_draw.tint_for(style_lock_text, backdrop_key({**row, "index": no})), key=no)
