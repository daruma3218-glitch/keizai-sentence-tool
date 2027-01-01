"""描く前の設計：1場面ごとに「何を伝えるか・どう見せるか・何と書くか」を先に決めてから、絵の指示を書く（2026-12-24）。

カラクリ経済学の「消費税」「ステルス値上げ」で、AIの最初の絵247枚のうち、人がそのまま使えたのは26枚だった
（図 10/138・グラフと数字の札 1/41・人や場所の絵 15/63）。替えられた絵の多くは、次の3つが原因だった。
- 図に必ず3〜5個の部品を描かせていた → 人が選んだのは、大きな人や物が1つと短い言葉、または左右に1つずつの比較
- その1文に文字どおり出てくる語を並べていた → 人は、要らない札を消し、足りない条件や「何の数字か」を短い言葉で足した
- その1文だけを見て描いていた → 前後の文の条件・何の数字か・対になる絵が抜けていた

この部品は、台本の前後と、番組の人が最後に採用した絵の手本（EXAMPLES）を渡し、要点・見せ方・書く言葉を決めさせてから、英語の指示を書かせる。
2027-01-01 からは、決まった部品と短い言葉で伝わる場面を、画像AIに頼まず board（コードが描く図・board_draw.py）で出す。「株価予想」で人が
外で作り直した絵86枚の多くが、札・台・式・矢印・メーターを、正確な文字で組んだ図だったため。図の画像代はかからない。BOARD_DRAW=off で止まる。
数字と、カタカナ・英字の名前だけは、台本にある物かをコードで確かめる（言葉づかいの決まりは増やさない）。
対象は、先生の出る世界観ロック（カラクリ）だけ。ほかのチャンネルの指示は変えない。
元の作り方に戻す時は、環境変数 SCENE_PLAN=off。
"""
import difflib
import json
import os
import re

import board_draw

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
視聴者はナレーションを聞きながら、数秒だけこの絵を見ます。この文で初めて分かること、または覚えてほしいことを1つ選び、それに最初に目が行く絵にします。意味の正確さ、続きの分かりやすさ、構図の変化の順に優先します。

1. point：誰の何が、どの条件で、どうなのかを日本語で短く書く
 - 「その場合」「この差」などは前後から指す対象だけを特定する。後で明かす答え・理由・数値は先に見せない。
 - 主役と、外すと意味が変わる条件（予想か実績か、比較の基準、もし・約・最大・単位など）を残す。対比なら両側を残す。誤解を示す時は誤解と分かる形にする。条件は絵を増やさず短い文字でよい。
 - 記事の形式・日付・社名・人数・理由は主役や条件でなければナレーションに任せる。point には必要な条件を含め、紛らわしければ末尾に（音声だけ：…）と添える。

2. form：見せ方を1つ選ぶ。文中の名詞を一つずつ描かない
 - person：気持ち・行動・語りかけ → 人を大きく1人（多くて2人）。表情・動作・持ち物で伝える
 - place：店・街・職場などの様子 → 場所を画面いっぱいに描く
 - term：言葉の意味・制度の名前・まとめの一言 → 大きな言葉や、原稿にある象徴的な物を1つ
 - number：金額・個数・割合・範囲 → 何の数かを添え、主役の数字を大きくする
 - versus：並列や対比 → 左右に同じ形の枠を並べる。並列は同格、対比は違う所だけ変える
 - flow：推移・因果・道順・計算 → 読む順に左から右へ。演算と変化を区別する
 迷ったら、場面の主役が最も少ない部品で伝わる形を選ぶ。
 type は form に合わせて決め直す：person・place・term は illustration、versus・flow は diagram、number はどちらでもよい。ただし入力の type が realphoto・map・chart の場面は替えない。

3. parts：大きな部品は3つまで
 - 人・物・札のかたまりを数えて3つまで、矢印は2本まで（端に小さく立つ先生は数えない）。4つ目が要ると思ったら、この文が言っていない物から消す。
 - 見れば分かる物（レジ・店・お金）に名札を付けない。きらめき・飾りの線・小さな絵を足さない。
 - 個数は数字で伝われば一つのまとまりで描く。数えさせる絵にする時は個数を正確に。量や金額は台本どおりの大小で、根拠のない比率や目盛りを付けない。
 - お金は、コインかお札の山（お札は薄い茶色の束）、または台本の金額を書いた値札で見せる。「¥」の記号や、何も書いていない値札・紙・画面を描かない。
 - 金額・個数・割合の場面（number）を prompt で描く時も、誰の・何の数字かが分かる主役の絵を必ず1つだけ入れ、main_picture に日本語で書く。文字だけの絵にしない。2つ以上にもしない。
 - 先生は板・札・文字の前に重ねない（横に立つ）。矢印は札や文字に付けず、すき間を空ける。

4. image_text：文字は、絵だけでは伝わらない物だけを書く
 絵と音声で分かる説明は書かない。画像AIに描かせる絵では、上限まで埋めず、短い語を2〜3つ、全体で15〜20字程度を目安に。金額・単位・式・誤読を防ぐ条件は長くなっても正確さを優先し、途中で切らない。
 - 予想の対象時点を優先し、公表日は比較に必要な時だけ添える。見通しの変更は「見通し」「予想」を残して実績と区別する。
 - 同じ対象が続く2枚目以降は長い見出しを繰り返さず、時点と対象を取り違えない最小限の語に絞る。別の年や会社と比べる時は区別できる部分を残す。
 - 図と同じ意味の見出し、既に説明した定義、問いの前置きは省く。セリフや説明は短く。説明の句で10字を超えるものは1枚に1つまで（金額・日付・式・固有名詞を除く）。
 - person・place：主役の言葉が無くても分かる時は、表情・動作・物だけで伝わるように描き、image_text は空の配列にする。心の中は、思い浮かべている物の絵を吹き出しに入れて見せる。せりふ・仮説・名前・必須条件がある時だけ、言葉を1つ書く（多くて2つ）。絵の中身を説明する札を足さない。
 - versus・flow：左右の物や順番の名前を、必要な時だけ短い語で書く（「減らす前」「税率1%」「55グラム」）。多くて4つ。
 - number・term：大きな数字や言葉に、何の数字か・どんな意味かが分かる短い句を添える（「減税分のうち値下げに回った割合」「過半数に5人足りない」）。多くて3つ。
 - 1つは18字まで。台本のとおりの言葉でなくてよいが、意味を変えない（「約」「もし」「最大」「〜の場合」「2年間だけ」などの条件を落とさない）。「この」「そう」などの指す言葉は、中身に置き換える。
 - 数字・年月日・人名・国名・会社名は、渡した台本に書いてある物だけを使う。自分で計算した数字を書かない。
 - せりふの文は、せりふを短くして吹き出しに書く。質問を文字にする時は「？」を含め、断定しない。
 - 同じ文字列は繰り返さない。「vs」は書かない。赤で強調するのは最大1か所。幅の両端は一組。対等なものは同じ色・同じ大きさで、片方だけ赤くしない。ほかの文字は黒か紺。

5. same_as：続き・対の場面は、対応する前の場面番号を書く。無ければ null。
 - 画像AIには前の絵も台本も見えない。今回の★同士では、同じ物の形・位置・色を同じ英文で毎回具体的に指定し（「前と同じ」だけでは不可）、変化だけを見せる。別のまとまりの絵の見た目を当てにしない。連続する図は短い対象名と条件を各図に残し、1枚でも読めるようにする。
 - 計算の図は左に元の値、中央に掛ける物など、右に結果。前の答えを次に使う時はその名称と形を保って右から左へ移す。金額は硬貨、倍率は目盛りなしのメーター、指標の水準は一本の棒など、意味が伝わる形を繰り返す。無関係な建物や飾りは省く。

【よく似た場面の描き分け】手本の題材や数字を借りず、今の文の役割に合わせる。
 - 範囲と推移：予想の幅は両端を同じ強さで横につなぎ、矢印なし。段階的な変更は前→後の順で、背景の出来事より金額を目立たせる。出発点・到達点はその値を大きく、振り返りは段差などで全体を見せる。
 - 変更後の値と変化量：変更前と後を区別し、原稿にある差額には「値下げ」など方向を添える。差を新しい値の札にしない。金額が段階で変わる時は、途中の値も全部見せる（board の steps）。画像AIの絵には、金額に比例しない棒や台を敷かない。
 - 導入と答え：転換は合図一つ。視聴者の仮説は「？」で疑問のまま示す。前の問いを否定するだけなら、必要な条件を残した問いの吹き出し一つと、その真下の×だけ。「違った」などを別の札にしない。やわらかな否定は表情でもよい。理由は言うまで待つ。まとめは覚えてほしい見方を一つ残す。
 - 誤解と事実の両方を伝える時は versus。×は誤解の枠の中だけ。×がなくても断定に見えないよう、誤解の札は必ず「？」で終える。×を文字に重ねず、parts と英文の位置をそろえる。
 - 名前の列挙と道順：二つの名前の紹介は横並びで矢印や演算なし。説明の道順は出発点→途中で使うもの→到達点。途中の要素が複数なら一組にまとめ、両端だけを直結しない。原稿にない段階は作らない。
 - 式は明示された演算だけを使い、結果は述べた時に初めて強調。式は記号も含む短い1枠（例「時給×労働時間＝賃金」）か、長ければ演算記号を隣の項に含め分割。記号が項の間で読めるようにし、同じ内容の札を重ねない。
 - 仮定と実際：「同じなら」はその条件を短く書き、固定した物に増減を付けない。反対向きの影響を比べる時は2本までの矢印で向きを示し、台本に大小があれば「少し」「影響大」などの語と長短で補う。矢印は各対象のすぐそばに置き、何への影響かと結果の方向を短く書く。比率は作らない。

6. この番組でよく直されたこと
 - 外国の話は、その国の旗・お金・店にする（円や日本の店にしない）。
 - 「働く人」「世帯」などの集まりは、職業や年代の違う人を3人ほど。会社員だけにしない。
 - 所得の低い世帯は、ぼろぼろの家や服で描かず、ふつうのアパートとふつうの服で描く。
 - 実在の会社や店に見える名前・ロゴを描かない。子どもの近くに酒を描かない。
 - 名前の出る実在の人（研究者・経営者・政治家）の顔を、想像で描かない。論文・本・大学や会社の建物など、その人の仕事が分かる物で見せる。
 - 日本列島の形を描く時は、沖縄を端の囲みに入れる。株価や為替の折れ線は、細かく上下する本物らしい値動きにする（まっすぐな線にしない）。
 - 人の表情は文の内容に合わせる（困っている・驚いている・ほっとしている）。

【type ごとの描き方】
- realphoto：実写の写真。"photorealistic documentary photograph, real photo, natural lighting" を入れ、日本語の文字は入れない（名前や年は、後からコードが札で入れる）。人の顔は画面の上半分に、左下は物の少ない所にする。
- map：実際の衛星写真のような地図。
- illustration・diagram・chart・decorative：番組の世界観に従う。prompt には「何を描くか」だけを書き、画風・画材・光の言葉は書かない。
- メタファー（国を動物にするなど）を勝手に加えない。

【prompt の書き方】
- 英語で書く。最初の1文で、いちばん大きく描く物を言う。次に、残りの部品の位置と大きさ、人の表情と動作、矢印の向き、背景。
- image_text の日本語は「」で囲んでそのまま書き、どこに（吹き出し・板・札・物の上）どの大きさで書くかと、赤い文字にする箇所（なければ赤なし）を言う。image_text に無い文字は書かせない。
- 最後に、各英文だけで主役・条件・増減の向き・演算が原稿と合うか、次の答えを先に描いていないかを確認する。上限を守り、音声で足りる一言をさらに省けないか見直す。

【出力】次の形の JSON 配列だけを返す（説明や囲みは付けない）
[{"no": 番号, "point": "…", "form": "person|place|term|number|versus|flow", "same_as": null, "board": null, "main_picture": "…", "parts": ["…"], "image_text": ["…"], "type": "illustration|diagram|realphoto|map|chart|decorative", "character": true か false, "prompt": "…"}]
board で出す場面は {"no": 番号, "point": "…", "form": "…", "same_as": null, "board": {…}} だけでよい。
character は、先生（番組の固定キャラ）が描かれる illustration の時だけ true。図で先生を出す時も prompt に必ず "the professor" と書く。"""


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
    ("ステルス値上げ", "「じゃあ、コストが下がったら、量も戻してくれるんですか？」→ flow｜下向き矢印の付いたコインの山 → 小さい袋が大きい袋になる絵。端で手を広げる先生｜「コスト」「量も戻る？」（次の「残念ながら、そう簡単にはいきません。」は、同じ絵で先生の表情だけ替える）"),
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
    ("消費税", "「元の税抜価格が1万円、いまの税率8%なら税込1万800円になる買い物かごです。」→ number｜食料品の入った買い物かご。左右の札｜「元の税抜価格 1万円」「税込 1万800円」（次の「減税分が全額値下げに回れば700円安くなりますね。」は、同じかごで右の札だけ替える）"),
    ("消費税", "「経済学には「機会費用」という考え方があります。」→ term｜大きな言葉の板。端で指さす先生｜「機会費用」"),
    ("消費税", "「所得が低い世帯と高い世帯を比べたら、より多く得をするのは、どちらでしょうか。」→ versus｜家と少ない買い物かごの前で困る人。家といっぱいの買い物かごの前で笑う人｜文字なし"),
    ("消費税", "「減税が始まった2027年の春、皆さんが仕事帰りにスーパーに立ち寄る場面を…」→ place｜桜の咲く道を、スーパーへ歩く仕事帰りの人たち｜「2027年」「スーパー」"),
    ("消費税", "「すごく便利で私もよく使っているんです。」→ person｜コンビニの席でコーヒーを飲む先生｜文字なし"),
)

# 「株価予想」で、人が最後に選んだ図を board で書いた例（2027-01-01）。答えの形をそのまま見せる
BOARD_EXAMPLES = (
    ("2025年末の日経平均について、野村證券の当初予想は4万2000円でした。実際の終値は5万339円で、8000円以上も上回ったのです。",
     {"kind": "bars", "title": "2025年末の日経平均", "picture": "stock_board", "bars": [{"label": "野村證券の予想", "value": "4万2000円", "tone": "yellow"}, {"label": "実際の終値", "value": "5万339円", "tone": "navy"}],
      "diff": "*8000円以上*上回った"}),
    ("2025年末について、専門家74人の平均予想は、4万1807円でした。",
     {"kind": "value", "picture": "people3", "caption": "専門家74人", "flag": "2025年末", "label": "日経平均の平均予想", "value": "4万1807円"}),
    ("予想の上昇率が高い年ほど、実際の上昇率も高くなるのでしょうか。",
     {"kind": "cards", "cards": [{"head": "予想の上昇率が", "arrow": "up", "tone": "yellow", "text": "高い年ほど"}, {"head": "実際の上昇率も", "arrow": "up", "tone": "navy", "text": "高い？"}], "join": ["？"]}),
    ("片方が高い年ほど、もう片方も高い。この関係が強いほど、数字はプラス1に近づきます。",
     {"kind": "gauge", "left": "−1", "center": "ゼロ", "right": "＋1", "at": 0.94, "cards": [{"head": "片方", "arrow": "up", "tone": "yellow", "text": "高い"}, {"head": "もう片方", "arrow": "up", "tone": "navy", "text": "高い"}]}),
    ("20年分をまとめると、この関係は見られませんでした。",
     {"kind": "cards", "title": "*20年分*の集計", "cards": [{"head": "予想の上昇率が", "arrow": "up", "tone": "yellow", "text": "高い年ほど"}, {"head": "実際の上昇率も", "arrow": "up", "tone": "navy", "text": "高い"}], "join": ["✕"]}),
    ("だからといって、反対を選べば当たるという根拠にはなりません。",
     {"kind": "words", "lines": ["反対を選べば当たる", "*根拠にならない*"], "professor": "palm"}),
    ("1社の予想が1年外れただけでは、判断できません。",
     {"kind": "words", "picture": "office", "lines": ["1社・1年だけでは", "*判断できない*"]}),
    ("上がるか下がるかだけを見た時も、コインを投げるのと変わりませんでした。",
     {"kind": "value", "picture": "dice", "title": "上がるか、下がるか", "label": "当てた割合", "value": "ほぼ半分"}),
    ("言い切る人ほど、詳しそうに見えませんか？",
     {"kind": "talk", "professor": "think", "shape": "thought", "lines": ["言い切る人ほど", "*詳しそう？*"]}),
    ("「7割の確率で上がる」と言った予想を集めて、本当に7割が上がったかを調べます。",
     {"kind": "gauge", "title": "「上がる」と言った確率", "left": "0%", "center": "50%", "right": "100%", "at": 0.7, "value": "7割"}),
    ("当たりやすい人を、あらかじめ見分けられるかは、分かっていません。",
     {"kind": "words", "picture": "people3", "lines": ["当たりやすさは", "*まだ不明*"]}),
    ("100万円を株に回して、1年で8%増えたら、8万円くらいの利益です。",
     {"kind": "cards", "cards": [{"head": "株に", "picture": "bills", "value": "100万円"}, {"head": "1年で", "picture": "line_up", "value": "8％増"}, {"head": "利益", "picture": "coins", "value": "約8万円", "result": True}], "join": ["→", "→"]}),
    ("見るのは、どんな筋書きを見込んだかと、最後の数字の二つです。",
     {"kind": "list", "title": "予想で見る*二つ*", "items": [{"text": "見込んだ筋書き"}, {"text": "最後の数字"}], "professor": "point"}),
)


def examples() -> str:
    return "【手本】番組で採用した絵をもとにした例（「台本の文」→ 見せ方｜部品｜絵に書いた言葉）。見せ方だけをまねる。中の物や数字は使わない\n" + "\n".join(f"- {text}" for _, text in EXAMPLES)


def boards_on() -> bool:
    """コードで描く図を使うか。BOARD_DRAW=off で、図も画像AIに描かせる前の作り方に戻る。"""
    return os.environ.get("BOARD_DRAW", "on").strip().lower() not in ("off", "0", "false")


def board_rules() -> str:
    """board（コードが描く図）の決まりと手本。"""
    names = "、".join(f"{name}＝{ja}" for name, ja in board_draw.pictures().items())
    shown = "\n".join(f"- 「{text}」→ {json.dumps(board, ensure_ascii=False)}" for text, board in BOARD_EXAMPLES)
    return f"""【board：コードが描く図。画像AIに頼まない】
下の部品と短い言葉で伝わる場面は、prompt を書かずに board を書く。コードが、決まった部品を正確な文字で描く。番組の人が最後に選んだ図の多くはこの形で、画像AIの図は、文字や形を直されることが多かった。
- number・versus・flow・term の場面と、先生の一言・問いかけは、まず board で書けるかを考え、書ける時は必ず board にする。
- board にしない場面（board は null。prompt を書く）：人の気持ち・行動や、店・街・職場の様子が主役の場面。一覧に無い物や、開ける・切る・並べるなどの動作を見せないと伝わらない場面。視聴者の暮らしを描く導入。
- その1枚だけで、何の話かと結論が分かるように書く：何の数字か（label か title）、いつの話か（when か flag）、値、変わった理由（why）や差（change・diff）。途中の値も、台本にある物は省かない。ただし、台本がまだ言っていない答えは先に出さない。
- 金額・割合・人数の場面（form が number）には、主役の絵（picture）を1つだけ入れる。誰の・何の数字かが一目で分かる物を選ぶ。文字だけの図にしない。2つ以上は入れない。数字が2つある時も、絵は1つのまま、value と note か、bars で見せる。
- 比べる・式・流れの場面（versus・flow・term）の cards は、札1枚に絵1つまで。
- 同じ意味には、動画を通して同じ絵と色を使う：利益・もうけ・税収＝coins、払うお金・貯金＝bills、家計＝wallet、給料・手当＝pay_envelope、倍率＝meter（下がった倍率＝meter_down）、相場や指標の水準＝bar_chart、1つの会社＝office、たくさんの会社＝skyscrapers、専門家＝people3、研究者＝economist、世帯＝family、消費者＝shopper、政府＝diet。予想・前＝yellow、実際・今＝navy。上がる＝青い上向き、下がる＝赤い下向き（自動で付く）。値上げ・増税など、上がると困る話では "bad":"up" を付ける（上向きが赤、下向きが青になる）。
- 続きの場面は、前と同じ kind・同じ絵・同じ並びのまま、新しく分かった所だけ足す。説明が済んだ札は "dim":true。対になる2つの場面も、同じ kind にする。
- title・札・値で同じ言葉を繰り返さない。title は20字、札の見出しは10字、1行は12字くらいまで。value は「6万2000円」「7割」のように、数字と単位だけ。
【board の形（この中から1つ）】
{board_draw.GUIDE_JA}
【picture に使える名前】
{names}
【board の手本】「台本の文」→ board。形の選び方と言葉の短さをまねる。中の物や数字は使わない
{shown}"""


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
  (2) 数字・言葉・変化・比べる物を見せる文：図を中央に大きく置く。余白がある時だけ先生を端に小さく立たせて手で示させる（図や文字に重ねない）。number と term は半分ほど、flow と versus は4つに1つほど。
- 客・店員・店主・会社員などは、同じ画風の一般の大人にする（character は false）。若い学生やパーカー姿の、別の固定キャラを作らない。
- 続きや対の図は配置をそろえる。独立した場面では構図を変える（引き・人物の寄り・手元のアップ・後ろ姿・左右の入れ替え）。「人と吹き出し」の絵は3枚続けない（間に、手元や物のアップ・場所の引き・左右の比較を入れる）。場所の話は場所の背景、数や言葉が主役の文は無地の背景。"""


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
    rules = RULES_JA + "\n\n" + examples() + ("\n\n" + board_rules() if boards_on() else "\n\n今回は board を使わない（どの場面も null にして prompt を書く）。")
    return rules, f"""動画「{title}」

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


_ENDS = {"0", "0%", "50%", "100%", "0割", "10割", "ゼロ"}  # 目盛りの両端と真ん中。台本に無くても、割合の図なら決まっている


def _words_of(answer: dict) -> list:
    """絵に書く言葉。board の場面は図の中の言葉。"""
    board = (answer or {}).get("board")
    if isinstance(board, dict) and boards_on():
        ends = {_plain(board_draw.plain(board.get(k))) for k in ("left", "center", "right")} & _ENDS
        made, _ = board_draw.clean(board, strict=False)
        return [t for t in board_draw.texts(made or {}) if _plain(t) not in ends]
    return _tidy((answer or {}).get("image_text"))


def unsupported(answer: dict, source: str) -> list:
    """絵に書く言葉のうち、台本に無い数字・名前が入っている物と、その理由。"""
    found = [(t, not_in_script(t, source)) for t in _words_of(answer)]
    return [f"「{t}」…{reason}" for t, reason in found if reason]


_AMOUNT_RE = re.compile(r"\d[\d,.]*(?:[兆億万千]\d*[\d,.]*)*(?:円|ドル|ユーロ|%|ポイント|人|社|倍|割)")


def _missing_gap(board: dict, sentence: str) -> str:
    """段・棒で並べた2つの値の差が、その文に書いてあるのに、図に無い時の、その差。"""
    parts = board.get("steps") if board.get("kind") == "steps" else board.get("bars") if board.get("kind") == "bars" else None
    if not isinstance(parts, list):
        return ""
    written = [_plain(p.get("value") or "") for p in parts if isinstance(p, dict)]
    values = [v for v in map(board_draw.number, written) if v is not None]
    gaps = {round(abs(a - b), 4) for i, a in enumerate(values) for b in values[i + 1:]} - {0}
    shown = _plain("".join(board_draw.texts(board)))
    for found in _AMOUNT_RE.findall(str(sentence or "").translate(_HALF)):
        unit = re.search(r"\D+$", found).group()
        same = any(unit in value for value in written) or unit == "ポイント" and any("%" in value for value in written)
        if same and round(board_draw.number(found) or 0, 4) in gaps and _plain(found) not in shown:
            return found
    return ""


def problems(answer: dict, source: str, row: dict = None) -> list:
    """言い直してもらう理由（台本に無い数字・名前、描けない図、主役の絵の無い金額の場面）。無ければ空。"""
    answer = answer or {}
    found = unsupported(answer, source)
    if isinstance(answer.get("board"), dict) and boards_on():
        _, why = board_draw.clean(answer["board"])
        if not why and answer.get("form") == "number" and len(_card_pictures(answer["board"])) > 1:
            why = "金額・割合の場面の主役の絵は1つだけにする（数字が2つなら、value と note か、bars にする）"
        gap = "" if why else _missing_gap(answer["board"], (row or {}).get("sentence"))
        if gap:
            why = f"この文にある差の「{gap}」が図に無い。board の {'change（steps の並びの外）' if answer['board']['kind'] == 'steps' else 'diff（bars の並びの外）'} に書く"
        if why:
            found.append(f"board：{why}")
    elif (answer.get("form") == "number" and answer.get("prompt") and not str(answer.get("main_picture") or "").strip()
          and ((row or {}).get("route") or (row or {}).get("type")) in (None, *OPEN_TYPES)):
        found.append("数字だけの絵です。誰の・何の数字かが分かる主役の絵を1つだけ決めて、main_picture・parts・prompt に入れる（2つ以上は入れない）。board で書ける時は board にする")
    return found


def redo_query(targets: list, script: list, title: str, answers: dict, source: str, reasons: dict = None) -> str:
    """直す理由のある場面だけ、同じ形で言い直してもらう文。reasons は {番号: 理由の一覧}（見直しの指摘など）。"""
    wrong = [{"直す理由": (reasons or {}).get(r["no"]) or problems(answers[r["no"]], source, r), "前の答え": answers[r["no"]]} for r in targets]
    return f"""動画「{title}」

【台本】★が今回の場面
{script_window(script, targets)}

【直してほしい場面】「直す理由」の所だけを直してください。数字と名前は、台本にある物だけを使い、計算した数字は書かず、言葉で言います。
{json.dumps(wrong, ensure_ascii=False)}

「前の答え」と同じ形の JSON 配列で、{len(wrong)} 件だけを返すこと。board の場面は board を、prompt の場面は image_text と prompt の中の同じ言葉の両方を直し、ほかは変えないこと。"""


def _strings(value, limit: int) -> list:
    return [str(v).strip()[:80] for v in (value if isinstance(value, list) else []) if str(v or "").strip()][:limit]


def board_of(row: dict):
    """コードが描く図の設計。無ければ None。"""
    blueprint = (row or {}).get("diagram_blueprint")
    board = blueprint.get("board") if isinstance(blueprint, dict) else None
    return board if isinstance(board, dict) and board.get("kind") in board_draw.KINDS else None


def _card_pictures(board: dict) -> list:
    """絵の入った札。"""
    cards = board.get("cards") if board.get("kind") == "cards" else None
    return [c for c in cards if isinstance(c, dict) and c.get("picture")] if isinstance(cards, list) else []


def _clean_board(answer: dict, source: str):
    """AI の書いた board を、台本に無い数字・名前を外して、描ける形にする。描けない時は None。"""
    if not isinstance(answer.get("board"), dict) or not boards_on():
        return None
    board, _ = board_draw.clean(answer["board"], strict=False)
    if board and answer.get("form") == "number":  # 主役の絵は1つだけ。ほかの札は、値や言葉があれば絵を外す
        shown = _card_pictures(board)
        main = next((c for c in shown if c.get("result")), shown[0] if shown else None)
        for card in shown:
            if card is not main and (card.get("value") or card.get("text") or card.get("arrow")):
                card.pop("picture")
    wrong = [t for t in _words_of(answer) if not_in_script(t, source)] if board else []
    if wrong:
        board, _ = board_draw.clean(board_draw.replace_texts(board, dict.fromkeys(wrong, "")), strict=False)
    return board


def board_plan(board: dict, answer: dict, no: int) -> dict:
    """board の場面の設計。英語の指示は、見直しの後の描き直しや、別の案を画像AIに頼む時のために持っておく。"""
    form = answer.get("form") if answer.get("form") in FORMS else {"cards": "versus", "steps": "flow", "change": "flow"}.get(board["kind"], "number")
    same_as, words = answer.get("same_as"), board_draw.texts(board)
    return {
        "no": no, "prompt": board_draw.prompt(board), "type": "diagram", "allowed_terms": words, "character": False,
        "diagram_blueprint": {
            "plan": 1, "point": str(answer.get("point") or "").strip()[:200], "form": form,
            "same_as": same_as if type(same_as) is int and same_as != no else None, "parts": [], "labels": words, "board": board,
        },
    }


def clean(answer: dict, row: dict, source: str, no: int = None):
    """AIの答えを、生成の工程が使う形にそろえる。使えない答えは None。"""
    answer = answer or {}
    given = row.get("route") or row.get("type") or "illustration"
    board = _clean_board(answer, source) if given in OPEN_TYPES else None
    if board:
        gap, place = _missing_gap(board, row.get("sentence")), "change" if board["kind"] == "steps" else "diff"
        if gap and not board.get(place):  # 言い直しても文中の差が図に無い時は、コードで書き足す
            board[place] = f"差は*{gap}*"
        return board_plan(board, answer, row["no"])
    prompt = str(answer.get("prompt") or "").strip()
    if not prompt:
        return None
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
        "Group each qualifier, label or direction with its own subject. Avoid unrelated illustrations. Leave consistent breathing room around the content. "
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
        "- Use red lettering for at most one focus, or none for equal peers. A range or a pair of equal peers is ONE focus: give both sides equal weight. "
        "Use black, navy or (on a dark board) white for the other letters.\n"
        "- Give peers matching cards and lettering. Preserve any specified difference in magnitude, "
        "direction or emphasis. Keep units, qualifiers, question marks and equation signs exactly as listed.\n"
    )


def readability_hint(lock: str, terms: list) -> str:
    """場面の英文を書いた後で決まる背景色と、問い・答えの位置を描画時に確認する。"""
    notes = []
    if re.search(r"^BOARD OF THIS IMAGE: [^\n]*(?:chalkboard|blackboard)\b", lock, re.MULTILINE | re.IGNORECASE):
        notes.append("Use bright white chalk for ALL lettering directly on the dark green board, including the "
                     "heading, even if the scene suggests navy or black. Keep dark lettering on white cards. "
                     "On the dark surface, use pale yellow for emphasis and arrows. Keep red lettering on white "
                     "cards only. Never use dark ink directly on dark green.")
    if len(terms) > 1 and any("？" in t or "?" in t for t in terms):
        notes.append("If a rejection mark is explicitly requested, place it with the rejected guess, "
                     "never beside the answer. Center it just below the question inside its own panel with a gap. "
                     "If there is an answer, keep it clearly separate on another line or panel. "
                     "Never add an unrequested mark.")
    return "\n\nREADABILITY (overrides conflicting color or placement above): " + " ".join(notes) if notes else ""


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


def with_request(prompt: str, request: str) -> str:
    """いま作った設計の文に、人の依頼を足す（種類を変えた作り直し・設計の無かった場面の候補）。人の依頼がいちばん強い。"""
    prompt, request, _ = without_professor(prompt, (request or "").strip()[:800])
    return prompt + (editor_request(request) if request else "")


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
    "- Do not write \"vs\". Preserve the relation described. Do not turn a range or a pair of names into "
    "a change, ranking or causal sequence. Use only the arrows or operations specified.\n"
)


# 強調は赤い文字で1か所だけ示すので、黄色い線は1本も描かせない（人が何度も消していた）
NO_ACCENT_MARKS = (
    "ACCENT MARKS: draw none. No short radiating tick lines (often yellow), sparkles, shine or burst strokes anywhere, not even "
    "beside the red text or the key object. This overrides any such wording in the content above, unless an \"Editor request\" "
    "asks for these marks. \"?\" and \"!\" symbols are not accent marks."
)

# 見直す AI に渡す読み方。文の細かい要素が全部は描かれていないことを、欠けと数えさせない（足すと、また部品が増える）
REVIEW_JA = """この絵は、設計（point＝伝えること・form＝見せ方・parts＝描く物・labels＝書く言葉）に沿って、わざと部品を少なくしています。
- 原稿と絵を直接照合し、point 自体が落とした条件も確認する。予想と実績、時点、単位、仮定、幅と変化、到達値と差、増減の向き、式、疑問と断定、否定の対象を取り違えていないか。
- 暗い地に直接書いた紺・黒などの見分けにくい文字や、正しい答えの先頭に見える否定の×は、内容が正しくても ok=false。文字色や×の位置の直し方を fix_hint に書く。
- 原稿の意味が正しく伝われば、背景の説明を音声に任せたことや、物の個数を文字で示したことは問題にしない。
- 書く言葉は、台本の文を短く言い直した物でよい。意味・条件・数字が文と違う時だけ誤りにする。
- 設計に board がある絵は、コードが決まった形と正確な文字で描いた図。形・余白・絵柄の好みは問題にしない。何の数字か・いつの話か・予想か実績か・向き・大小・式・疑問と断定が、台本と違う時だけ ok=false にし、どう直すかを reason に書く。
- fix_hint は指定された文字と部品のまま直せる描画ミスだけに使う。許可文字そのものの誤り・必須条件の欠落は ok=false、reason に直す語を書き、fix_hint は空文字。札や矢印を増やさない。"""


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
