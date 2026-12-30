#!/usr/bin/env python3
"""variant_review.py — 素材画面の「手直し」「追加の候補」の絵を、できた直後に見直す（判定と合否）。

2026-12-22 社長「素材スタジオで生成する時に、自分で見直しして、何度もスタッフが生成する手間を省く」→「作って本番に入れて」。

「消費税２」（241場面）を目で見た結果、最初の絵では正しかった文字が、手直しの時に変わっていた
（№98 の 19.6% が 9.6%、№198 の「給付額」が「給与額」）。12/21〜22 の依頼文 152件のうち 26件は言い直し。
一括生成の絵には見直しがあったが、手直しと追加の候補には無かった。

- 判定役は PC のサブスク CLI（従量の LLM API へは切り替えない）。見えた事実だけを答えさせ、合否はコードで決める
- 見る物は3つ: 原稿の数字・言葉と合うか／頼んだことが入ったか／頼んでいない所が大きく変わっていないか
- 編集者が頼んだ文字・表現は、原稿と違っていても誤りにしない
- 判定できなかった時は「未確認」。描き直しもしない

実画像27組（「消費税２」）での確かめ: 直すべき8組は8組とも指摘、問題のない12組のうち11組を合格にした。
№134（減税の始まる年が違う）は前後の文に年が無く、AI だけでは見逃した。原稿全体の年月と照らす wrong_dates で拾っている。
"""

import json
import logging
import re
import unicodedata
from collections import Counter

import layout_check
from limb_qa import _attachment

JUDGE = ("gpt-6.3-astra", "high")
JUDGE_TIMEOUT = 180
LABEL = "手直しの見直し"

SYSTEM = ("あなたは動画の図解・イラストの検品担当です。添付画像を見て、指示された形式の JSON だけを返してください。"
          "ほかの操作はしません。")

_COMMON_RULES = """【文字の見方】
- 画像の中の文字を、数字・記号・単位まで1文字ずつ、見えたとおりに texts に書き写す（原稿に合わせて直さない）。
- text_errors には、原稿か依頼と食い違う文字だけを書く。
  数字の桁や小数点の欠け・別の数字、年や月の違い、別の言葉への書き換わり（給付額→給与額）、言葉の途中の欠け
  （付加価値税→付加価値）、読めない・崩れた文字、見出しと中身の食い違い（「税率」の見出しの下に金額）。
- 前後の文に書いてある年月や対象とも照らす（例: 前の文が「2026年9月の統計」なら、その数字に「2025年」と付くのは誤り）。
- 次は誤りではない: 言葉の言い換え・要約・省略で意味が変わらないもの、依頼で頼まれた文字、
  目盛りや飾りの数字、原稿に無いだけで食い違ってはいない見出しや補足、商品名など背景の小さな文字。
- 右上の、暗い板に白い「イメージ」の字は、実写風の絵にスタジオが入れる印。誤りにも、頼んでいない変化にもしない。
- certain は、原稿か依頼の文字とはっきり食い違うと言える時だけ true。推測や好みは false。"""

_EDIT_PROMPT = """1枚目が直す前の画像、2枚目が、編集者の依頼で直した後の画像です。2枚目を検品してください。

この画像を出す場面の原稿:
前の文: {before}
★この場面の文: {sentence}
次の文: {after}

編集者の依頼: {instruction}

{rules}

【依頼の見方】
- 依頼を1つずつの作業に分け、requests に書く。2枚目で終わっていれば done は "yes"、一部だけなら "partly"、
  入っていなければ "no"。画像だけでは確かめられない（ほかの場面の画像を使う等）なら "unknown"。
- 大きさ・位置の依頼は、1枚目と2枚目で実際に変わったかを見る。言われた物だけが変わり、ほかの物の大きさが
  変わっていないかも見る（「%だけ小さく」で数字まで小さくなったら "partly"）。程度の好みでは落とさない。

【頼んでいない変化の見方】
- 1枚目にあった文字・数字・人物・物が、依頼に無いのに消えた・別の物になった・増えたら unrequested に書く。
- 依頼のために必要な位置の調整、色や線のわずかな差、画質の差は書かない。
- 見る人がすぐ気づき、直さないと使えない変化だけ serious を true にする。

JSON だけを返す:
{{"texts": ["見えた文字"],
 "text_errors": [{{"seen": "9.6%", "correct": "19.6%", "why": "30字以内", "certain": true}}],
 "requests": [{{"task": "20字以内", "done": "yes", "missing": "足りない点を30字以内。無ければ空"}}],
 "unrequested": [{{"what": "30字以内", "serious": false}}],
 "fix": "直す所があれば、画像AIへの依頼文を日本語で。直す物と直した後の姿だけを短く具体的に。無ければ空"}}"""

_NEW_PROMPT = """添付の画像は、動画の次の場面のために新しく描いた候補です。検品してください。

この画像を出す場面の原稿:
前の文: {before}
★この場面の文: {sentence}
次の文: {after}

編集者の希望: {instruction}

{rules}

【内容の見方】
- requests には、編集者の希望を1つずつの作業に分けて書く。入っていれば done は "yes"、一部だけなら "partly"、
  入っていなければ "no"、画像だけでは確かめられなければ "unknown"。希望が無ければ空の一覧。
- wrong_meaning には、絵の内容が原稿と逆・別の話になっている時だけ書く（増える話なのに減っている等）。
  表現の好みや、要素が少ないことは書かない。無ければ空。

JSON だけを返す:
{{"texts": ["見えた文字"],
 "text_errors": [{{"seen": "9.6%", "correct": "19.6%", "why": "30字以内", "certain": true}}],
 "requests": [{{"task": "20字以内", "done": "yes", "missing": "足りない点を30字以内。無ければ空"}}],
 "wrong_meaning": "30字以内。無ければ空",
 "fix": "直す所があれば、画像AIへの依頼文を日本語で。直す物と直した後の姿だけを短く具体的に。無ければ空"}}"""


def _text(value, limit=60) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?(?:万\d[\d,]*)?(?:兆|億|万)?(?:円|%|年|か月|月|日|人|件|倍|割|ポイント)")


def _numbers(text) -> list:
    """単位つきの数字を、書き方の違い（全角・空白・桁の区切り）をそろえて取り出す。"""
    flat = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).replace("％", "%").replace("ヶ月", "か月")
    return [n.replace(",", "") for n in _NUMBER.findall(flat)]


def clipped_numbers(texts, script, allowed="") -> list:
    """画像の数字が、原稿の数字の先頭が欠けた形になっているか（19.6%→9.6%、4万4,659円→4,659円）。

    原稿・依頼にその数字がそのまま有る時と、正しい数字も画像に有る時は数えない。1桁の数（1% と 21%）と年数
    （20年 と 2020年）は、別の話のことが多いので見ない。戻り値は [(見えた数, 正しい数)]。
    """
    seen = [n for t in texts or [] for n in _numbers(t)]
    known = _numbers(script)
    asked = set(_numbers(allowed))
    found = []
    for number in dict.fromkeys(seen):
        if number in known or number in asked or number.endswith("年") or sum(c.isdigit() for c in number) < 2:
            continue
        whole = [k for k in known if len(k) > len(number) and k.endswith(number) and k not in seen]
        if len(set(whole)) == 1:
            found.append((number, whole[0]))
    return found


_DATE = re.compile(r"(\d{4})年(\d{1,2})月")


def wrong_dates(texts, manuscript, allowed="") -> list:
    """画像の「年＋月」が原稿のどこにも無く、同じ月で年の違うものなら原稿に有るか（2026年4月と2027年4月）。

    戻り値は [(見えた年月, 原稿で一番多い年月, それしか無いか)]。同じ月が原稿に無い時は、計算で出した年月かもしれないので言わない。
    """
    def dates(value):
        flat = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))
        return [(year, int(month)) for year, month in _DATE.findall(flat)]

    known, asked = Counter(dates(manuscript)), dates(allowed)
    found = []
    for year, month in dict.fromkeys(dates("／".join(str(t) for t in texts or []))):
        same_month = [(count, y) for (y, m), count in known.items() if m == month]
        if same_month and (year, month) not in known and (year, month) not in asked:
            found.append((f"{year}年{month}月", f"{max(same_month)[1]}年{month}月", len(same_month) == 1))
    return found


def _with_layout(query: str) -> str:
    """検品の頼み方に、見た目の基本（layout_check）を足す。"""
    rules, answer = query.rsplit("JSON だけを返す:\n", 1)
    rules = rules.replace("- 依頼のために必要な位置の調整、", "- 依頼のために必要な位置の調整（消した・足した後に、残りを並べ直した・そろえた・"
                          "大きさを少し変えた）、")
    return (rules + layout_check.RULES_JA + "\n\nJSON だけを返す:\n"
            + answer.replace(' "fix": "', " " + layout_check.FIELDS + ',\n "fix": "'))


def verdict(data: dict, *, script: str, instruction: str = "", edited: bool, manuscript: str = "", layout: bool = False) -> dict:
    """判定役の答えから合否を決める。戻り値 {"ok", "problems": [文], "fix", "from_source", "wrong_text": [見えた文字]}。

    from_source=True は、頼んでいない所まで変わったので、直した後の絵ではなく直す前の絵からやり直す合図。
    wrong_text は、文字の誤りか見た目だけが理由の時の、その文字と見た目の種類（同じ誤りを何度も自動で描き直さないための控え）。
    layout=True なら、見た目の基本（文字の中央ずれ・消した跡の空きなど）も合否に入れる。
    """
    problems, fixes, wrong, named_words = [], [], [], []
    texts = [str(t) for t in data.get("texts") or [] if isinstance(t, (str, int, float))]
    errors = [e for e in data.get("text_errors") or [] if isinstance(e, dict) and e.get("certain") is True]
    for error in errors[:4]:
        seen, correct = _text(error.get("seen"), 30), _text(error.get("correct"), 30)
        if not seen and not correct or seen == correct:
            continue
        why = _text(error.get("why"), 40)
        problems.append(f"文字「{seen}」は「{correct}」のはず" if correct else f"文字「{seen}」：{why or '原稿と合わない'}")
        wrong += [seen] if seen else []
        named_words += [w for w in (seen, correct) if w]
    named = " ".join(problems).replace(",", "")
    for seen, whole in clipped_numbers(texts, script, instruction):
        if seen not in named:
            problems.append(f"数字「{seen}」は原稿では「{whole}」")
            fixes.append(f"画像の「{seen}」を「{whole}」に直す。")
            wrong.append(seen)
    for seen, usual, single in wrong_dates(texts, manuscript, instruction):
        if seen not in named:
            problems.append(f"「{seen}」は原稿に出てこない（原稿は「{usual}」{'' if single else 'など'}）")
            wrong.append(seen)
            if single:  # 直す先が1つに決まる時だけ、描き直しの指示に入れる
                fixes.append(f"画像の「{seen}」を「{usual}」に直す。")
    text_only = len(problems)
    for task in [t for t in data.get("requests") or [] if isinstance(t, dict)]:
        if task.get("done") in ("no", "partly"):
            detail = _text(task.get("missing"), 40)
            problems.append(f"依頼「{_text(task.get('task'), 24)}」が" + ("入っていない" if task["done"] == "no" else "一部だけ")
                            + (f"（{detail}）" if detail else ""))
    changed = [_text(u.get("what"), 40) for u in data.get("unrequested") or []
               if isinstance(u, dict) and u.get("serious") is True] if edited else []
    # 文字の誤りとして挙げた物と同じ変化は、2度書かない（直した後の絵の、その文字だけを直せばよい）
    changed = [what for what in changed if what and not any(w in what for w in named_words)]
    problems += [f"頼んでいない変化：{what}" for what in changed]
    meaning = "" if edited else _text(data.get("wrong_meaning"), 40)
    if meaning:
        problems.append(f"原稿と内容が違う：{meaning}")
    only_text = len(problems) == text_only
    looks = layout_check.found(data) if layout else {"kinds": [], "problems": [], "fix": ""}
    asked_fix = [_text(data.get("fix"), 600)] if problems else []  # 見た目だけの時は、見た目の直しだけを頼む
    problems = list(dict.fromkeys(problems + looks["problems"]))[:5]
    wrong += [layout_check.MARK + kind for kind in looks["kinds"]]
    only_text = only_text and bool(problems)
    fix = " ".join(dict.fromkeys([*asked_fix, *fixes, looks["fix"]])).strip() if problems else ""
    return {"ok": not problems, "problems": problems, "fix": fix, "from_source": bool(changed),
            "wrong_text": sorted(set(wrong)) if only_text else []}


def review(image_path, *, sentence: str, before: str = "", after: str = "", instruction: str = "",
           source_path=None, manuscript: str = "", job_id: str = "", channel: str = "", generate=None, layout: bool = False) -> dict:
    """1枚を見直す。戻り値は verdict() の形。判定できなければ ok=None と理由だけを返す。

    source_path は直す前の絵（手直しの時）。manuscript は原稿全体（年月の照合だけに使い、判定役へは送らない）。
    layout=True なら、見た目の基本も見る（2026-12-30 カラクリ）。
    """
    if generate is None:
        import subscription_runtime
        generate = subscription_runtime.generate
    edited = bool(source_path)
    try:
        attachments = [_attachment(p) for p in ([source_path] if edited else []) + [image_path]]
        query = (_EDIT_PROMPT if edited else _NEW_PROMPT).format(
            before=_text(before, 400) or "（なし）", sentence=_text(sentence, 600) or "（なし）",
            after=_text(after, 400) or "（なし）", instruction=str(instruction or "").strip()[:2000] or "（なし）",
            rules=_COMMON_RULES)
        if layout:
            query = _with_layout(query)
        text, _payload = generate(SYSTEM, query, model=JUDGE[0], effort=JUDGE[1], attachments=attachments,
                                  tool="sentence", channel=channel, label=LABEL, job_id=job_id,
                                  timeout=JUDGE_TIMEOUT, max_tokens=2500, notify=False)
        match = re.search(r"\{[\s\S]*\}", text or "")
        data = json.loads(match.group(0)) if match else None
        if not isinstance(data, dict) or not isinstance(data.get("texts"), list):
            raise ValueError("unreadable verdict")
    except Exception as exc:
        reason = str(getattr(exc, "reason", "") or type(exc).__name__)[:40]
        logging.warning("Variant review was not completed: %s", reason)
        return {"ok": None, "problems": [], "fix": "", "from_source": False, "wrong_text": [], "error": reason}
    return verdict(data, script=" ".join([before, sentence, after]), instruction=instruction, edited=edited,
                   manuscript=manuscript, layout=layout)
