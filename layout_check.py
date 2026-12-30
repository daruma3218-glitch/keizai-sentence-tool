"""見た目の基本の見直し：文字の中央ずれ・ふぞろい・重なり・消した跡の空き・余分な物（2026-12-30 カラクリだけ）。

12/30 の Sayumi さん「ボックスの中の文字が左右中央揃えになっていなかったり、イイ感じにやっといてよ～的なところが気が利かない」。
見直しの AI は、誤字・意味・頼んだ事が入ったかだけを見ていて、文字をわざとずらした3枚を3枚とも合格にしていた
（同じ AI に普段の会話のように聞くと3枚とも気づく。ただし直さなくてよい物まで挙げるので、見る物を並べて決める）。

- 決めた5つだけを答えさせ、合否はコードで決める。中央ずれと消した跡の空きは必ず、ほかは「すぐ気づく」と答えた物だけを数える
- 最初の一括生成（verifier → pipeline）と、手直し・追加の候補（variant_review）の両方で使う
- 直す時は描き直さず、その絵の見た目だけを直す（edit_brief.py で、残す物と置き方まで画像AIに伝える）
"""
import os
import re

KINDS = {"off_center": "文字が枠の中央からずれている", "gap": "消した・動かした跡が空いている", "uneven": "並ぶ物がふぞろい",
         "touching": "重なり・切れ", "extra": "無くてもよい物がある"}
ALWAYS = ("off_center", "gap")  # 程度の答えが揺れても、見れば分かる物。ほかは serious の時だけ
MARK = "見た目："  # 画面の指摘の先頭に付ける。文字の誤りと見分ける

RULES_JA = """【見た目の基本】言われなくても直しておく所を layout に書く。見るのは次の5つだけ。好みや、もっと良くする案は書かない。
- off_center: 枠・札・吹き出しの中の文字が、上下か左右の中央から、ひと目で分かるほどずれている（片側の余白が反対側の2倍以上が目安。
  箇条書きや、人物・絵と並べて片側に寄せた文字は除く）
- gap: 物を消した・動かした跡に大きな空きが残る、相手のいない矢印・「×」「＝」などの記号だけが残る、全体が片側に寄っている
- uneven: 並んでいる同じ役目の枠・札・文字の、高さ・大きさ・位置がそろっていない（変化・大小・強調を見せるためにわざと変えた物は除く）
- touching: 文字・枠・矢印・人物が、重なっている、触れている、画面の端で切れている（人物の胸から下・腕の先が画面の外なのは普通なので除く）
- extra: この場面の文を聞きながら数秒見る絵として、無くても意味が変わらない絵・札・線がある（背景の板の柄は除く）。消してよい物を名指しで書く
serious は、見る人がすぐ気づき、直さないと使いにくい時だけ true。
layout_fix には、off_center・gap と、serious が true の物だけを直す依頼文を日本語で書く。何を、何にそろえて、どこへ置くか（枠の中央・等間隔など）を
言い切る。ピクセルの数は書かない。文字と数字は変えない。無ければ空。"""

FIELDS = ('"layout": [{"kind": "off_center | gap | uneven | touching | extra", "what": "どこの何が、どうなっているか。40字以内", "serious": true}], '
          '"layout_fix": "見た目だけを直す依頼文。無ければ空"')


def wanted(style_lock_text, kind="diagram") -> bool:
    """見た目の基本も見る絵か（先生の出るカラクリの、図とイラスト）。LAYOUT_CHECK=off で、見る前の形に戻る。"""
    return ("THE PROFESSOR" in (style_lock_text or "") and kind in ("diagram", "chart", "illustration")
            and os.environ.get("LAYOUT_CHECK", "on").strip().lower() not in ("off", "0", "false"))


def _text(value, limit):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def found(data) -> dict:
    """AIの答えから、直す見た目を取り出す。{"kinds": [種類], "problems": [画面に出す文], "fix": 依頼文}"""
    kinds, problems = [], []
    rows = (data or {}).get("layout")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("kind") not in KINDS:
            continue
        kind, what = row["kind"], _text(row.get("what"), 50)
        if what and (kind in ALWAYS or row.get("serious") is True):
            kinds.append(kind)
            problems.append(MARK + what)
    problems = list(dict.fromkeys(problems))[:3]
    return {"kinds": sorted(set(kinds)), "problems": problems,
            "fix": (_text((data or {}).get("layout_fix"), 600) or "次の所を直してください。" + "／".join(p[len(MARK):] for p in problems)) if problems else ""}
