"""手直しの依頼を、絵を見てから画像AIへの指示に書き直す（2026-12-30 カラクリだけ）。

12/30 の Sayumi さん「左上の○○のイラストを消して、と指示をして、配置の調整をして、という作業が多い」「微修正を指示しても言うことを聞いてくれない」。
それまでは打った文をそのまま画像AIへ渡し、「ほかは整えるな・並べ直すな」を付けていた（11/19 に「指示していない所まで変わる」を直した時の文）。
消した所に穴や、相手のいない「×」が残った。「消費税」の手直し222件（12/21〜24）では、配置・大きさ・そろえが50件、消すが40件、
矢印・線が14件あり、直前と同じ頼みの言い直しが23件あった。スタッフは、別の AI に頼みの文を書かせてから貼ることもしていた。

- 依頼と絵を AI に見せ、消した後の置き直しまで含めた英語の指示を書かせる。画像AIには、元の依頼と一緒に渡す（食い違う時は元の依頼が勝つ）
- 動かしてよいのは、依頼のために必要な所だけ。小さな物を消すだけの時は、ほかを動かさせない
- 「場面173の封筒を」のように、ほかの場面を指す依頼では、その場面の絵も見せる（画像AIには見えていない）
- 間に合わない・答えが使えない時は、それまでの頼み方（打った文のまま）で描く。手直しは止めない
- 契約の枠の中の AI だけを使う（従量の LLM API へは切り替えない）
"""
import contextvars
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as WaitTimeout

from limb_qa import _attachment

MODEL = ("claude-opus-5-6", "high")
TIMEOUT = 90   # 1回の呼び出しの上限（秒）
PATIENCE = 75  # スタッフを待たせる上限（秒）。ふつうは12〜20秒
LABEL = "手直しの指示"
OTHER_SCENES = 2  # 見せる「ほかの場面」の数の上限
_SCENE = re.compile(r"(?:場面|シーン|№|No\.?)\s*([0-9０-９]{1,4})", re.IGNORECASE)

SYSTEM = ("あなたは、動画の絵の手直しを画像AIに頼む係です。編集者の短い依頼と、直す前の絵を見て、画像AIへの英語の指示だけを書きます。"
          "ほかの操作はしません。")

PROMPT = """1枚目は、日本語の解説動画で、ナレーションに合わせて数秒だけ出す絵です。編集者の依頼どおりに直すための、画像AI（画像編集）への英語の指示を書いてください。
{others}
前の文: {before}
★この場面の文: {sentence}
次の文: {after}

編集者の依頼:
{instruction}

【書き方】
- 絵を見て依頼の狙いをくみ取り、対象を、画面での位置と見た目で言い切る（「矢印を左向きに」なら、どの矢印の先を、どちらへ向けるか）。
  位置は画面を見る人から見た左右で書く。大きさは「about 25% larger」のように程度まで書く。
- 物を消す時は、それに付いた名札・枠・矢印・飾りも一緒に消し、下の背景を自然に埋める。相手がいなくなる「×」「＝」や矢印も残さない。
- 消した・足した・動かした後に大きな空きや片寄りが出る時だけ、残る物をどこへ置き直すか（中央・等間隔・大きさ）まで書く。
  飾りの線・出典・ロゴ・1語など小さな物を消すだけの時は、ほかの物は動かさないと書く。
- 触る枠・札・吹き出しの文字は、上下左右の中央に置く。並ぶ同じ役目の物は、高さ・大きさ・間隔をそろえる。文字・枠・矢印・人物を重ねず、画面の端で切らない。
- 依頼に「」で書かれた言葉は、1字も変えずに「」で写す。残す文字と数字も「」で写し、変えないと書く。言われていない文字・数字・人物・物を足さない。
- 「そのまま」「変えないで」と言われた物は、形・位置・大きさを変えないと書く。
- 依頼が「このセリフに合う絵に」のような作り直しの時は、主役を1つ、大きな部品は3つまでで、新しい場面を具体的に書く。セリフの言葉を一つずつ絵にしない。
- 先生・教授・新居先生・新井先生は、この番組の先生（the professor）。依頼に無ければ、顔・髪・眼鏡・服を変えないと書く。
- 絵の種類・画風・線の太さ・配色・背景は、依頼に無ければ変えないと書く。
- 文の意味は、依頼の狙いを知るためだけに使う。ナレーションの言葉を絵に足さない。

英語の指示だけを返す（日本語の文字の引用はよい）。前置き・説明・見出しの飾りは要らない。2,500字以内。"""


def wanted(style_lock_text) -> bool:
    """この頼み方をするチャンネルか（先生の出るカラクリ）。EDIT_BRIEF=off で、打った文のまま頼む形に戻る。"""
    return ("THE PROFESSOR" in (style_lock_text or "")
            and os.environ.get("EDIT_BRIEF", "on").strip().lower() not in ("off", "0", "false"))


def scenes_named(instruction: str, no="") -> list:
    """依頼の中で指している、ほかの場面の番号。"""
    named = [str(int(n)) for n in _SCENE.findall(str(instruction or ""))]
    return [n for n in dict.fromkeys(named) if n != str(no)][:OTHER_SCENES]


def _clean(text) -> str:
    """画像AIへ渡せる指示だけを残す。使えない答えは空。"""
    text = re.sub(r"^```\w*\s*|\s*```$", "", str(text or "").strip()).strip()
    letters = len(re.findall(r"[A-Za-z]", text))
    if letters < 40 or letters < len(re.findall(r"[ぁ-んァ-ヴ一-龥]", text)):  # 短すぎる・日本語の断り書きなど
        return ""
    return text[:4000]


def within(seconds, call):
    """call() を待つのは seconds 秒まで。間に合わなければ None（頼んだ仕事は裏で終わるに任せる）。"""
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="edit-brief")
    try:
        return pool.submit(contextvars.copy_context().run, call).result(timeout=seconds)
    except WaitTimeout:
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def write(image_path, instruction, *, sentence="", before="", after="", others=(), channel="", job_id="", generate=None) -> str:
    """画像AIへの英語の指示。作れない時は空を返す（呼び出し側は、打った文のまま頼む）。

    others: [(場面の番号, 絵の場所)]。依頼で指している、ほかの場面の絵。
    """
    instruction = str(instruction or "").strip()
    if not instruction:
        return ""
    if generate is None:
        import subscription_runtime
        generate = subscription_runtime.generate
    deadline = time.monotonic() + PATIENCE

    def give_up():
        if time.monotonic() > deadline:
            raise TimeoutError("edit brief")  # 待つのをやめた後は、混んだワーカーへ頼み続けない

    try:
        note = "".join(f"\n{i}枚目は、依頼に出てくる場面{no}の絵です。画像AIには見えないので、使う物の見た目を言葉で具体的に書いてください。"
                       for i, (no, _path) in enumerate(others, 2))
        query = PROMPT.format(others=note, before=str(before or "")[:400] or "（なし）", sentence=str(sentence or "")[:600] or "（なし）",
                              after=str(after or "")[:400] or "（なし）", instruction=instruction[:2400])
        attachments = [_attachment(p) for p in [image_path, *(path for _no, path in others)]]
        answer = within(PATIENCE, lambda: generate(
            SYSTEM, query, model=MODEL[0], effort=MODEL[1], attachments=attachments, tool="sentence", channel=channel, label=LABEL,
            job_id=job_id, timeout=TIMEOUT, max_tokens=2500, notify=False, cancel_check=give_up))
        brief = _clean(answer[0]) if answer else ""
        if not brief:
            logging.warning("Edit brief was not usable: %s", "timeout" if answer is None else "answer")
        return brief
    except Exception as exc:
        logging.warning("Edit brief was not written: %s", str(getattr(exc, "reason", "") or type(exc).__name__)[:40])
        return ""
