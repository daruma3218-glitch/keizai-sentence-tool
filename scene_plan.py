"""描く前の設計：1場面ごとに「何を伝えるか・どう見せるか・何と書くか」を先に決めてから、絵の指示を書く（2026-12-24）。

カラクリ経済学の「消費税」「ステルス値上げ」で、AIの最初の絵247枚のうち、人がそのまま使えたのは26枚だった
（図 10/138・グラフと数字の札 1/41・人や場所の絵 15/63）。替えられた絵の多くは、次の3つが原因だった。
- 図に必ず3〜5個の部品を描かせていた → 人が選んだのは、大きな人や物が1つと短い言葉、または左右に1つずつの比較
- その1文に文字どおり出てくる語を並べていた → 人は、要らない札を消し、足りない条件や「何の数字か」を短い言葉で足した
- その1文だけを見て描いていた → 前後の文の条件・何の数字か・対になる絵が抜けていた

この部品は、台本の前後と、番組の人が最後に採用した絵の手本（EXAMPLES）を渡し、要点・見せ方・書く言葉を決めさせてから、英語の指示を書かせる。
数字と、カタカナ・英字の名前だけは、台本にある物かをコードで確かめる（言葉づかいの決まりは増やさない）。
対象は、先生の出る世界観ロック（カラクリ）だけ。ほかのチャンネルの指示は変えない。
元の作り方に戻す時は、環境変数 SCENE_PLAN=off。
"""
import difflib
import json
import os
import re

FORMS = ("person", "place", "term", "number", "versus", "flow")
# 見せ方を選び直してよい種類。写真・地図・正確に描いたグラフは、別の工程が決める
OPEN_TYPES = ("illustration", "diagram", "decorative")
MAX_TEXTS = 4  # 絵に書く言葉の数の上限。見せ方ごとの目安（人や場所は2つまで等）は決まりの文に書く（ここで減らすと、何も書いていない札が残る）
NO_LETTERS = "nothing (no letters there)"  # 言葉を外した所。空のままだと「札に　　と書く」という指示になり、空の札や別の字が描かれる
BEFORE, AFTER = 6, 4  # 今回の場面の前後に、台本を何文ずつ読ませるか
# 毎回同じ決まり文句（監修の紹介・登録のお願い・締めのあいさつ）。番組が持っている定型の動画と写真を使うので、絵を足さない
FIXED_LINE = re.compile(
    r"チャンネル登録(?!者)|高評価(?:ボタン|を(?:お願い|押))|コメント欄(?:に|で|へ|まで).*(?:ください|お願い|お待ち)|監修のもとで?、?(?:制作|作成|お届け)"
    r"|^では、始めましょう|^次回も.*お届けします|^皆さんからの疑問や考えが集まると")

SYSTEM = (
    "You are the storyboard director of a Japanese explainer video. For every scene you first decide the single point, "
    "the way to show it and the few words to write on the picture, and only then write a precise English image prompt. "
    "Return only a JSON array. No markdown, no commentary."
)

RULES_JA = """あなたは、日本語の解説動画の絵コンテを描く係です。台本の1文ごとに、絵を描く前に「何を伝えるか・どう見せるか・何と書くか」を決め、そのあとで画像AIへの英語の指示を書きます。

【描く前に決めること（最優先）】
番組の人は、AIの最初の絵を次のように直してきました：部品の多い図を「人や物を大きく1つ」の絵か、部品の少ない図に替える／要らない札を消す／足りない条件や「何の数字か」を書く／グラフの目盛りや余計な棒を消す／対になる場面の絵をそろえる。最初からそうなるように決めてください。

1. point：この場面で伝えること
 - 絵だけを見た人に分かってほしいことを、主語・条件・比べる相手まで入れて、日本語の1文で書く。
 - 「この差」「その場合」「割合」などは、前後の台本を読んで、何のことかに置き換える。
 - 文が「〜と比べて」「〜に対して」「〜ではなく」と言う時は、比べる相手（減税がなかった場合・ほかの国・ほかの世帯など）も point に入れ、絵にも描く。
 - その文がまだ言っていないこと（次の文の話・先の結論）は入れない。

2. form：見せ方を1つ選ぶ
 - person：気持ち・困りごと・疑問・せりふ・行動・語りかけ → 人を大きく1人（多くて2人）。表情と動作と手に持つ物で伝える
 - place：店・街・職場などの様子 → 場所を画面いっぱいに描く
 - term：言葉の意味・制度の名前・まとめの一言 → 言葉を大きく書いた板。要る時だけ意味を1行添える
 - number：数字が主役 → 数字を大きく
 - flow：前と後の変化・原因と結果・お金や物の動き → 2つか3つの物を矢印でつなぐ。3つに収まらない時は、この文が言っている1か所だけを描く
 - versus：同時にある2つを比べる → 左右に1つずつ。同じ大きさ・同じ描き方で、違う所だけを変える
 迷ったら person を選ぶ。
 type は form に合わせて決め直す：person・place・term は illustration、versus・flow は diagram、number はどちらでもよい。ただし入力の type が realphoto・map・chart の場面は替えない。

3. parts：大きな部品は3つまで
 - 人・物・札のかたまりを数えて3つまで、矢印は2本まで（端に小さく立つ先生は数えない）。4つ目が要ると思ったら、この文が言っていない物から消す。
 - 見れば分かる物（レジ・店・お金）に名札を付けない。きらめき・飾りの線・小さな絵を足さない。
 - 絵を先に決める：文字を全部消しても、何の場面かが分かる絵にする。
 - 量や金額の大小は大きさで見せ、どちらが大きいかを文と同じにする。
 - お金は、コインかお札の山、または台本の金額を書いた値札で見せる。「¥」の記号や、何も書いていない値札・紙・画面を描かない。
 - 先生は板・札・文字の前に重ねない（横に立つ）。矢印は札や文字に付けず、すき間を空ける。

4. image_text：文字は、絵だけでは伝わらない物だけを書く
 番組の人が最後に選んだ絵は、人や場所の絵が文字なしか1つ、図が短い語を2〜4つ、数字の札が数字と「何の数字か」の句で2〜3つだった。説明の文は減らし、主役の言葉は落とさない。
 - 主役の言葉：それが無いと何の話か分からない、国の名前・年や時期・制度や店の名前（「軽減税率」「給付金」「イートイン」）・いちばん大事な数字（「100%」「8%→1%」）。前の場面に書いた物でも、もう一度書く（見る人は1枚ずつ見る）。人や場所の絵でも、看板・札・吹き出しの中に1つ書く。
 - 説明の文：図を見れば分かる結論（「どちらも同じ」「値段はそのまま」など）は、下に書き足さない。10字を超える句は、1枚に1つまで。
 - person・place：主役の言葉が無くても分かる時は、表情・動作・物だけで伝わるように描き、image_text は空の配列にする。心の中は、思い浮かべている物の絵を吹き出しに入れて見せる。せりふそのものが主役の文、名前を知らせる文の時だけ、言葉を1つ書く（多くて2つ）。絵の中身を説明する札を足さない。
 - versus・flow：左右の物や順番の名前を、短い語で書く（「減らす前」「税率1%」「55グラム」）。多くて4つ。
 - number・term：大きな数字や言葉に、何の数字か・どんな意味かが分かる短い句を添える（「減税分のうち値下げに回った割合」「過半数に5人足りない」）。多くて3つ。
 - 1つは18字まで。台本のとおりの言葉でなくてよいが、意味を変えない（「約」「もし」「最大」「〜の場合」「2年間だけ」などの条件を落とさない）。「この」「そう」などの指す言葉は、中身に置き換える。
 - 数字・年月日・人名・国名・会社名は、渡した台本に書いてある物だけを使う。自分で計算した数字を書かない。
 - せりふの文は、せりふを短くして吹き出しに書く。
 - 同じ言葉を2回書かない。「vs」は書かない（変化は矢印、比べる時は左右に並べる）。
 - いちばん大事な言葉か数字を1つだけ赤い文字にし、ほかは黒か紺にする。並べる札は、札の大きさと文字の大きさをそろえる。

5. same_as：続きの場面・対の場面をそろえる
 - 前の場面と同じ物を比べ続ける時、「前と後」「一方と他方」のように対になる時は、そろえる場面の番号を書き、同じ物・同じ並べ方・同じ大きさにして、変わった所だけを変える。無ければ null。
 - 画像AIは前の絵を見られないので、そろえる物の見た目（形・色・位置）を、両方の prompt に同じ言葉で具体的に書く。

6. この番組でよく直されたこと
 - 外国の話は、その国の旗・お金・店にする（円や日本の店にしない）。
 - 「働く人」「世帯」などの集まりは、職業や年代の違う人を3人ほど。会社員だけにしない。
 - 所得の低い世帯は、ぼろぼろの家や服で描かず、ふつうのアパートとふつうの服で描く。
 - 実在の会社や店に見える名前・ロゴを描かない。子どもの近くに酒を描かない。
 - 人の表情は文の内容に合わせる（困っている・驚いている・ほっとしている）。

【type ごとの描き方】
- realphoto：実写の写真。"photorealistic documentary photograph, real photo, natural lighting" を入れ、日本語の文字は入れない。
- map：実際の衛星写真のような地図。
- illustration・diagram・chart・decorative：番組の世界観に従う。prompt には「何を描くか」だけを書き、画風・画材・光の言葉は書かない。
- メタファー（国を動物にするなど）は使わない。

【prompt の書き方】
- 英語で書く。最初の1文で、いちばん大きく描く物を言う。次に、残りの部品の位置と大きさ、人の表情と動作、矢印の向き、背景。
- image_text の日本語は「」で囲んでそのまま書き、どこに（吹き出し・板・札・物の上）どの大きさで書くかを言う。image_text に無い文字は書かせない。

【出力】次の形の JSON 配列だけを返す（説明や囲みは付けない）
[{"no": 番号, "point": "…", "form": "person|place|term|number|versus|flow", "same_as": null, "parts": ["…"], "image_text": ["…"], "type": "illustration|diagram|realphoto|map|chart|decorative", "character": true か false, "prompt": "…"}]
character は、先生（番組の固定キャラ）が描かれる illustration の時だけ true。"""


# 手本：番組の人が最後に採用した絵（(動画, 「台本の文」→ 見せ方｜部品｜絵に書いた言葉)）。決まりを増やすより、これをまねさせる
EXAMPLES = (
    ("ステルス値上げ", "「それは、気のせいではありません。」→ person｜こちらを指さす先生だけ。無地の背景｜文字なし"),
    ("ステルス値上げ", "「なぜ企業はこっそり量を減らすのか。」→ flow｜大きい箱 → 小さい箱。端で考える先生｜文字なし"),
    ("ステルス値上げ", "「昔は、もっと入っていた気がする」→ person｜困った顔で考える先生。吹き出しの中に、中身の多い袋 → 少ない袋の絵｜文字なし"),
    ("ステルス値上げ", "「楽しみにしていたお菓子の袋を開ける。」→ person｜笑顔で袋を開ける男性の寄り｜文字なし（次の「貴重な楽しいひとときです。」は、同じ男性・同じ机で、食べている所）"),
    ("ステルス値上げ", "「冷蔵庫にたしか卵が残っていたなぁ」→ person｜買い物かごを持って考える女性。吹き出しの中に卵の絵｜文字なし"),
    ("ステルス値上げ", "「あれ、10円上がってる」→ person｜棚の前で値札を見る女性。吹き出し｜「あれ、10円上がってる」"),
    ("ステルス値上げ", "「ポテトチップスを一つ売ると、手元に残る利益は10円です。」→ flow｜ポテトチップスの袋 → 10円玉｜「一つ売ると」「10円」"),
    ("ステルス値上げ", "「ひとつめの案は、量は60グラムのまま、一袋160円に。」→ number｜はかりに載った袋。値段の札｜「60g」「160円」（次の「もう一つの案は…」も、同じ袋・同じはかりで数字だけ替える）"),
    ("ステルス値上げ", "「皆さんなら、どちらが買いやすいですか？」→ versus｜真ん中で両手を広げる先生。左にコインの山、右に袋｜「値段が同じ」「内容量が同じ」"),
    ("ステルス値上げ", "「行動経済学では、こうした基準を「参照点」と呼びます。」→ term｜言葉のカード。端で手を向ける先生｜「参照点」"),
    ("ステルス値上げ", "「じゃあ、コストが下がったら、量も戻してくれるんですか？」→ flow｜下向き矢印の付いたコインの山 → 小さい袋が大きい袋になる絵。端で手を広げる先生｜「コスト」「量を戻す」（次の「残念ながら、そう簡単にはいきません。」は、同じ絵で先生の表情だけ替える）"),
    ("ステルス値上げ", "「そうなれば、前回の減量だけでは追いつきません。」→ person｜頭を抱えて慌てる会社の人3人｜文字なし"),
    ("ステルス値上げ", "「ここで大きいのは、ライバルの存在です。」→ person｜商品をはさんでにらみ合う2つの会社の人｜「A社」「B社」"),
    ("ステルス値上げ", "「私の大学の近くに、よく行く中華料理屋さんがあります。」→ place｜中華料理店に入る先生｜文字なし"),
    ("消費税", "「皆さんならどう思いますか。」→ person｜片手を広げて語りかける先生だけ。無地の背景｜文字なし"),
    ("消費税", "「減税したのに何も変わってないじゃないかと思いませんか。」→ person｜怒ったり困ったりする男女4人。吹き出しの中に、少しだけ減るコインの山の絵｜文字なし"),
    ("消費税", "「食料品が値上がりすると、どのくらい減税後の値段が押し上げられるのでしょうか。」→ person｜レシートを持って悩む女性。吹き出しの中に、食料品と赤い上向き矢印の絵｜文字なし"),
    ("消費税", "「先ほど、消費減税によって1万800円の商品が1万100円になると紹介しました。」→ flow｜買い物袋 → 同じ買い物袋。端で指さす先生｜「1万800円」「1万100円」「消費減税」"),
    ("消費税", "「対象はパンや米など46品目の基本的な食料品で、もとの税率は6%でした。」→ number｜大きな数字とパンと米。端で手を向ける先生｜「6%」"),
    ("消費税", "「転嫁率が100%。」→ number｜数字の板。端で指さす先生｜「転嫁率」「100%」「減税金額＝安くなった分」"),
    ("消費税", "「店内で食べると税込1,100円、持ち帰りなら1,080円で、払う金額の差は20円です。」→ number｜お弁当。左右に並べた2つの金額。その下に差額｜「店内 1,100円」「持ち帰り 1,080円」「差額20円」"),
    ("消費税", "「元の税抜価格が1万円、いまの税率8%なら税込1万800円になる買い物かごです。」→ number｜食料品の入った買い物かご。左右の札｜「元の税抜価格 1万円」「いまの税率 1万800円」（次の「減税分が全額値下げに回れば700円安くなりますね。」は、同じかごで右の札だけ替える）"),
    ("消費税", "「経済学には「機会費用」という考え方があります。」→ term｜大きな言葉の板。端で指さす先生｜「機会費用」"),
    ("消費税", "「所得が低い世帯と高い世帯を比べたら、より多く得をするのは、どちらでしょうか。」→ versus｜家と少ない買い物かごの前で困る人。家といっぱいの買い物かごの前で笑う人｜文字なし"),
    ("消費税", "「減税が始まった2027年の春、皆さんが仕事帰りにスーパーに立ち寄る場面を…」→ place｜桜の咲く道を、スーパーへ歩く仕事帰りの人たち｜「2027年」「スーパー」"),
    ("消費税", "「すごく便利で私もよく使っているんです。」→ person｜コンビニの席でコーヒーを飲む先生｜文字なし"),
)


def examples() -> str:
    return "【手本】番組の人が最後に採用した絵（「台本の文」→ 見せ方｜部品｜絵に書いた言葉）。見せ方だけをまねる。中の物や数字は使わない\n" + "\n".join(f"- {text}" for _, text in EXAMPLES)


def enabled(style_lock_text: str) -> bool:
    """この設計を使うチャンネルか（先生の出るカラクリの世界観ロック）。SCENE_PLAN=off で元の作り方に戻る。"""
    return ("THE PROFESSOR" in (style_lock_text or "")
            and os.environ.get("SCENE_PLAN", "on").strip().lower() not in ("off", "0", "false"))


def draws_every_scene(profile: dict) -> bool:
    """選んだ枚数まで、どの場面にも絵を付けるチャンネルの設定か（原稿を入れる画面の説明に使う。生成の側は pipeline._draws_every_scene）。"""
    return bool(profile.get("style_lock") and profile.get("beat_mode") and enabled(profile.get("worldview_desc") or ""))


def _world_block(worldview: str) -> str:
    return f"""【世界観（どの絵にもシステムが自動で付ける設定文）】
---
{worldview.strip()}
---
- 先生（THE PROFESSOR）は、全体の4割ほどの場面に出す。続けて出てよい。prompt には "the professor" と書く。出し方は2つ。
  (1) 語りかけ・問いかけ・まとめ・意見・「私」の話の文：先生を主役に描く。考える・指さす・手を広げる・うなずく等の動作で、表情は設定文のとおり。
  (2) 数字・言葉・変化・比べる物を見せる文：小さな図を真ん中に大きく置き、先生を端に小さく立たせて手で示させる（図や文字に重ねない）。number と term は半分ほど、flow と versus は4つに1つほど。
- 客・店員・店主・会社員などは、同じ画風の一般の大人にする（character は false）。若い学生やパーカー姿の、別の固定キャラを作らない。
- 構図を1枚ごとに変える（引き・人物の寄り・手元のアップ・後ろ姿・左右の入れ替え）。「人と吹き出し」の絵は3枚続けない（間に、手元や物のアップ・場所の引き・左右の比較を入れる）。場所の話は場所の背景、数や言葉が主役の文は無地の背景。"""


def _paragraph(row: dict):
    return (row.get("chapter_index"), row.get("block_index"))


def script_window(script: list, targets: list) -> str:
    """今回の場面に★を付けた、前後の台本。段落の切れ目は空行。"""
    rows = sorted((r for r in script or [] if str(r.get("sentence") or "").strip()), key=lambda r: int(r.get("no") or 0))
    want = {r["no"] for r in targets}
    at = [i for i, r in enumerate(rows) if r.get("no") in want]
    if not at:  # 台本全体を渡されない時（1場面だけの作り直しなど）は、その場面の段落を読ませる
        return "\n".join(f"★{r['no']}：{str(r.get('sentence') or '').strip()}\n（この文のある段落：{str(r.get('block_text') or '').strip()[:600]}）"
                         for r in targets)
    lines, last = [], None
    for r in rows[max(0, at[0] - BEFORE):at[-1] + AFTER + 1]:
        if last is not None and _paragraph(r) != _paragraph(last):
            lines.append("")
        if last is None or r.get("chapter_index") != last.get("chapter_index"):
            lines.append(f"〔章：{r.get('chapter_title') or ''}〕")
        lines.append(f"{'★' if r.get('no') in want else '　'}{r.get('no')}：{str(r['sentence']).strip()}")
        last = r
    return "\n".join(lines)


def query(targets: list, script: list, title: str, worldview: str, user_instructions: str = "") -> tuple:
    """（毎回同じ決まり, 今回の場面）の2つの文。前の方は使い回せるように分ける。"""
    items = [{"no": r["no"], "type": r.get("route") or r.get("type") or "illustration",
              **({"visual_hint": r["visual_hint"]} if r.get("visual_hint") else {})} for r in targets]
    editor = f"\n【番組からの指示（最優先）】\n{user_instructions.strip()}\n" if (user_instructions or "").strip() else ""
    return RULES_JA + "\n\n" + examples(), f"""動画「{title}」

【台本】★が今回の場面。ほかは前後の台本（読むだけ。空行は段落の切れ目）
{script_window(script, targets)}

【今回の場面と、仮の type】
{json.dumps(items, ensure_ascii=False)}
{editor}
{_world_block(worldview)}

必ず {len(targets)} 件を、この順で返すこと。"""


# ---- 答えを機械で確かめる（数字と名前だけ） ----
_HALF = str.maketrans("０１２３４５６７８９％．，＋－", "0123456789%.,+-")
_NAME_RE = re.compile(r"[ァ-ヴー]{3,}|[A-Za-z]{2,}")
# 「1グラムあたり」「1人」「2つ」などの数え方は、台本に数字が無くても意味を変えない。金額・割合・年などは照らす
_COUNT_RE = re.compile(r"(?<![\d.])(?:1(?=グラム|キロ|リットル|人|枚|個|回|本|袋|杯|食|冊|社|か月|カ月|ヶ月|日|つ)|[2-9](?=つ))")


def _plain(text) -> str:
    return re.sub(r"[,\s　]", "", str(text).translate(_HALF))


def _numbers(text) -> set:
    return set(re.findall(r"\d+(?:\.\d+)?", _plain(text)))


def not_in_script(text: str, source: str) -> str:
    """絵に書く言葉の数字・名前が台本に無ければ、その理由を返す。あれば空。"""
    missing = sorted(_numbers(_COUNT_RE.sub("", _plain(text))) - _numbers(source))
    if missing:
        return f"台本に無い数字：{'・'.join(missing)}"
    plain = _plain(source)
    names = [w for w in _NAME_RE.findall(str(text).translate(_HALF)) if w not in plain]
    return f"台本に無い名前：{'・'.join(names)}" if names else ""


def _tidy(value) -> list:
    out = []
    for raw in value if isinstance(value, list) else []:
        text = re.sub(r"\s+", " ", str(raw or "")).strip().strip("「」").strip()
        if text and text not in out:
            out.append(text)
    return out


def _texts(value, source: str) -> tuple:
    kept, dropped = [], []
    for text in _tidy(value):
        fits = len(text) <= 40 and len(kept) < MAX_TEXTS and not not_in_script(text, source)
        (kept if fits else dropped).append(text)
    return kept, dropped


def unsupported(answer: dict, source: str) -> list:
    """絵に書く言葉のうち、台本に無い数字・名前が入っている物と、その理由。"""
    found = [(t, not_in_script(t, source)) for t in _tidy((answer or {}).get("image_text"))]
    return [f"「{t}」…{reason}" for t, reason in found if reason]


def redo_query(targets: list, script: list, title: str, answers: dict, source: str) -> str:
    """台本に無い数字・名前を書いた場面だけ、同じ形で言い直してもらう文。"""
    wrong = [{"直す理由": unsupported(answers[r["no"]], source), "前の答え": answers[r["no"]]} for r in targets]
    return f"""動画「{title}」

【台本】★が今回の場面
{script_window(script, targets)}

【直してほしい場面】絵に書く言葉に、台本に無い数字か名前が入っています。台本にある物だけで言い直してください。計算した数字は書かず、言葉で言います。
{json.dumps(wrong, ensure_ascii=False)}

「前の答え」と同じ形の JSON 配列で、{len(wrong)} 件だけを返すこと。image_text と、prompt の中の同じ言葉の両方を直し、ほかは変えないこと。"""


def _strings(value, limit: int) -> list:
    return [str(v).strip()[:80] for v in (value if isinstance(value, list) else []) if str(v or "").strip()][:limit]


def clean(answer: dict, row: dict, source: str, no: int = None):
    """AIの答えを、生成の工程が使う形にそろえる。使えない答えは None。"""
    prompt = str((answer or {}).get("prompt") or "").strip()
    if not prompt:
        return None
    given = row.get("route") or row.get("type") or "illustration"
    form = answer.get("form") if answer.get("form") in FORMS else ""
    kind = given
    if given in OPEN_TYPES:
        kind = answer.get("type") if answer.get("type") in ("illustration", "diagram") else given
        if form in ("versus", "flow"):
            kind = "diagram"
        elif form in ("person", "place", "term"):
            kind = "illustration"
    texts, dropped = _texts(answer.get("image_text"), source)
    if kind in ("realphoto", "map"):
        texts = []
    for text in dropped:  # 台本に無い数字・名前は、絵にも書かせない（残す言葉の一部と同じ字は消さない）
        prompt = prompt.replace(f"「{text}」", NO_LETTERS)
        if not any(text in kept for kept in texts):  # 「50」を外しても「1950s」を欠けさせない
            prompt = re.sub(rf"(?<!\d)(?<!\d[.,]){re.escape(text)}(?![.,]?\d)", "", prompt)
    same_as = answer.get("same_as")
    return {
        "no": row["no"], "prompt": prompt, "type": kind, "allowed_terms": texts,
        "character": answer.get("character") is True and kind == "illustration",
        "diagram_blueprint": {
            "plan": 1, "point": str(answer.get("point") or "").strip()[:200], "form": form,
            "same_as": same_as if type(same_as) is int and same_as != row["no"] else None,
            "parts": _strings(answer.get("parts"), 5), "labels": texts, **({"dropped": dropped} if dropped else {}),
        },
    }


def is_number_card(spec) -> bool:
    """数字の札（値が1〜2個で、調べた実データのグラフでない）か。3個以上を比べる時と推移は、正確に描くグラフのまま。"""
    return isinstance(spec, dict) and not spec.get("research") and len(spec.get("series") or []) <= 2


def is_planned(row: dict) -> bool:
    blueprint = (row or {}).get("diagram_blueprint")
    return isinstance(blueprint, dict) and bool(blueprint.get("plan"))


# ---- 画像AIへの決まり（generator が使う） ----
PICTURE_HINT = {
    "diagram": (
        "This image is an EXPLANATION BOARD, not a story scene (follow the diagram look in the channel art style). "
        "Draw only the parts described below: at most three large parts and at most two bold arrows (the professor "
        "standing small at one side, when described, does not count). "
        "The viewer must get the message in one second. "
    ),
    "illustration": "Draw the scene described below as one clear illustration with one large main subject. ",
}


def text_policy(terms: list) -> str:
    if not terms:
        return ("*** TEXT POLICY (CRITICAL) ***\n- NO text in this image: no labels, numbers, captions, titles, signs "
                "with readable words, Japanese or English (unless an \"Editor request\" asks for a text).\n")
    listed = "\n".join(f"  {i}. 「{t}」" for i, t in enumerate(terms, 1))
    return (
        "*** TEXT POLICY (CRITICAL) ***\n"
        "- Write exactly these Japanese texts, character for character, each one exactly once "
        f"(unless an \"Editor request\" removes or changes one):\n{listed}\n"
        "- Write no other text, number, unit, caption, title, sign or English word anywhere (unless an \"Editor request\" asks for it), "
        "and do not draw the 「」 marks.\n"
        "- The letters are large, bold and easy to read on a phone: the main text is at least one eighth of the frame "
        "height, and no text is smaller than one fourteenth of it. A long text may be broken into two lines at a natural place.\n"
        "- Only the single most important word or number is red; the other letters are black, navy or (on a dark board) white.\n"
        "- Texts that stand side by side have the same letter size, and their cards have the same size.\n"
    )


def editor_request(request: str) -> str:
    """人の依頼。設計の文・書く言葉の一覧・部品の数より強い（画像AIへの決まりの中の "Editor request" は、この見出しを指す）。"""
    return ("\nEditor request (highest priority; follow it even where it differs from the description, the list of texts "
            f"or the number of parts above): {request.strip()}")


# 人が「先生を外して」と頼んだ時は、設計の文からも先生を外す。外さないと、先生の見本と「同じ人を描く」指示が付く。
# 「先生が消しゴムを持つ」（絵の中の動き）・「先生は削除しないで」・「先生なしだと寂しい」は拾わない
_TEACHER = r"(?:先生|教授)"
_SOMEONE = r"(?:人|男性|女性|店員|客|母親|父親|主婦|会社員)"
_WITHOUT_PROFESSOR = re.compile(
    # 先生は描かない・先生の絵を消して・先生（左）は不要
    _TEACHER + r"(?:の?(?:姿|絵|イラスト|画像|人物|部分|キャラ(?:クター)?))?(?:だけ)?(?:[（(][^）)]{1,6}[）)])?(?:は|を|も|、)?\s*"
    r"(?:(?:描か|出さ|入れ|入ら|映さ|写さ|登場させ|置か|載せ)(?:な[いく]|ず(?!、))|(?:なし|無し|ナシ)(?!だと|に(?:な|見))|不要"
    r"|(?:いら|要ら)な[いく]|(?:いり|要り|必要あり)ません|必要な[いし]|(?:削除|消去|カット)(?!し(?:ない|なく))"
    r"|(?:消し|外し|抜い|省い|取り除い|除い)て(?!全|ほか|他|残り)|消す|外す|除く(?!全|ほか|他|人)|抜き|(?:無く|なく)[すし]|やめ[てる]|取って|とって)"
    # 先生と吹き出しを消して・先生のいない構図で
    r"|" + _TEACHER + r"(?:と[^、。\nの]{1,8}(?:は|を|も)(?:不要|削除|消して|外して)|[のが]いない(?!の|と))"
    # 先生を店員に変えて・先生ではなく一般の女性に・先生以外の人にして
    r"|" + _TEACHER + r"を[^、。\n]{0,10}" + _SOMEONE + r"に(?:変え|替え|差し替え|置き換え|して)"
    r"|" + _TEACHER + r"(?:ではなく|じゃなくて?|の代わりに)[^、。\n]{0,10}" + _SOMEONE + r"(?:に|を$)|" + _TEACHER + r"以外の人に"
    # 人物なし・人は描かないで
    r"|(?:^|[、。\s])人物?(?:は|を|も)?(?:なし|不要|描かな|消し)")
_PROFESSOR = re.compile(
    r"(?:先生|教授)(?:の(?:姿|絵|イラスト|画像|人物|部分|キャラクター?))?(?:だけ)?(?:[（(][^）)]{1,6}[）)])?(?:は|を|も|、)?\s*"
    r"(?:(?:描か|出さ|入れ|映さ|写さ|登場させ|置か|載せ)(?:な[いく]|ず)|(?:なし|無し|ナシ)(?!だと|に(?:な|見))|不要"
    r"|(?:いら|要ら)な[いく]|(?:いり|要り|必要あり)ません|必要な[いし]|(?:削除|消去|カット)(?!し(?:ない|なく))"
    r"|(?:消し|外し|抜い|省い|取り除い|除い)て(?!(?:全部|ほか|他|残り))|消す|外す|除く|抜き|(?:無く|なく)[すし]|やめ[てる]|取って|とって)"
    r"|(?:先生|教授)(?:のいない|がいない(?!の)|ではなく|じゃなくて|の代わりに|以外の人)|(?<!の)人物?(?:は|を)?(?:なし|不要|描かな|消し)")
_PROFESSOR = re.compile(r"\b(?:the|a)\s+(?:small\s+)?professor\b|\bprofessor\b", re.IGNORECASE)


def without_professor(prompt: str, request: str) -> tuple:
    """人の依頼が先生を外す物なら、（先生を外した設計の文, 先生の語を言い換えた依頼, True）。違えば、そのままと False。"""
    if not _WITHOUT_PROFESSOR.search(request or ""):
        return prompt, request, False
    if _PROFESSOR.search(prompt):
        prompt = (_PROFESSOR.sub("the presenter", prompt) + " (The presenter is removed in this version: draw nobody in that place, "
                  "unless the Editor request names another person to draw there.)")
    return prompt, re.sub(r"[一-龥]{0,3}(?:先生|教授)", "説明役の人物", request), True


def with_texts(prompt: str, before: list, after: list) -> str:
    """人が絵に書く言葉を直した時、設計の文の中の前の言葉も替える。

    同じ順番の所を「直した言葉」と見る（1つ直して1つ足しても、直した言葉が消えない）。無くなった言葉の所は「文字なし」にする。
    足した言葉は、文字の無い札があればそこに書く（台本に無い数字を外した札に、人が言葉を戻した時）。
    """
    before = list(before or [])
    swaps = {}
    for _, a, b, c, d in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        for old, new in zip(before[a:b], after[c:d] + [""] * (b - a)):
            if old not in after:
                swaps[old] = "" if new in before else new
    for text in after:
        if text not in before and text not in swaps.values():
            prompt = prompt.replace(NO_LETTERS, f"「{text}」", 1)
    for old, new in swaps.items():
        prompt = prompt.replace(f"「{old}」", f"「{new}」" if new else NO_LETTERS)
    return prompt


def another_version(prompt: str, request: str, number: int) -> str:
    """素材選びの「新しく作る」の指示：同じ設計のまま、最初の絵と違う構図で描く。人の依頼があれば、それがいちばん強い。

    以前の決まり文句（_build_scene_fix_prompt）は、その1文だけを見て、部品3〜5個の図を頼んでいた。
    """
    prompt, request, _ = without_professor(prompt, request.strip()[:800])
    change = "the camera distance and the position of the main subject" if number % 2 else "the viewpoint, the pose and which side things are on"
    text = (f"{prompt}\n\nNEW VERSION {number}: keep the same point and the same Japanese texts, but make the composition clearly "
            f"different from the description above: change {change}.")
    return text + (editor_request(request) if request else "")


REQUIREMENTS = (
    "- Nothing overlaps: people, the professor and objects never cover any text or card, and arrows keep a clear gap "
    "from cards and letters.\n"
    "- Do not add small icons, decorations, extra cards, extra arrows, axes, scales or legends that are not described below.\n"
    "- Do not write \"vs\". Show a change with one arrow, and a comparison by placing two things side by side.\n"
)


# 強調は赤い文字で1か所だけ示すので、黄色い線は1本も描かせない（人が何度も消していた）
NO_ACCENT_MARKS = (
    "ACCENT MARKS: draw none. No short radiating tick lines (often yellow), sparkles, shine or burst strokes anywhere, not even "
    "beside the red text or the key object. This overrides any such wording in the content above, unless an \"Editor request\" "
    "asks for these marks. \"?\" and \"!\" symbols are not accent marks."
)

# 見直す AI に渡す読み方。文の細かい要素が全部は描かれていないことを、欠けと数えさせない（足すと、また部品が増える）
REVIEW_JA = """この絵は、設計（point＝伝えること・form＝見せ方・parts＝描く物・labels＝書く言葉）に沿って、わざと部品を少なくしています。
- point が正しく伝わるかを見る。文の中の細かい物が描かれていないだけなら、欠けや問題にしない。
- 書く言葉は、台本の文を短く言い直した物でよい。意味・条件・数字が文と違う時だけ誤りにする。
- fix_hint に、部品・説明の札・矢印を増やす提案を書かない。"""


def batches(rows: list, size: int) -> list:
    """段落の途中で分けずに束を作る。1段落が大きい時だけ、その段落を分ける。"""
    paragraphs = []
    for r in rows:
        if paragraphs and _paragraph(paragraphs[-1][-1]) == _paragraph(r) and _paragraph(r) != (None, None):
            paragraphs[-1].append(r)
        else:
            paragraphs.append([r])
    out = []
    for group in paragraphs:
        pieces = [group[i:i + size] for i in range(0, len(group), size)]
        for piece in pieces:
            if out and len(out[-1]) + len(piece) <= size:
                out[-1].extend(piece)
            else:
                out.append(list(piece))
    return out
