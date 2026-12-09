"""ロシア解体新書の「図解スタジオと同じ絵」（2026-12-09 三者MTG）。

さゆみさん「素材スタジオと図解スタジオで出てくる絵のテイストが違う。図解スタジオの方が好き」
→ 社長「基本丸コピにしましょう。ロシアの方の素材に」。

図解スタジオ（zukai-tool）の指示をそのまま写す。写し元（2026-12-09 時点・zukai-tool ef2fbab）:
- 世界観（人物・背景・通貨）: zukai-tool/prompter.py の WORLDVIEW_PRESETS["roshia"]
- 種類ごとの絵のタッチ・カラフル可: zukai-tool/prompter.py の【必須ルール】7・8
- 画像生成の画風の一文: zukai-tool/generator.py の _build_full_prompt の style_hints

図解スタジオ側を直したら、ここも同じ文に直す（tests/test_zukai_style.py が写しの一致を確かめる）。
これまでの素材スタジオの見た目（淡いグレーの配色・実写優先の世界観）は、案件のテイスト
「これまでの素材スタジオ」で選べる（channels.json の roshia の styles）。
"""

PRESET = "zukai_roshia"

# zukai-tool/prompter.py WORLDVIEW_PRESETS["roshia"] の写し
WORLDVIEW_ROSHIA_JA = """
【ロシア解体新書 世界観（既定スタイル・全プロンプトに適用）】
※これは「画風・舞台のスタイル指定」であり情報の追加ではない。下の【必須ルール】9
（excerpt外の情報禁止）の**例外**として全プロンプトに適用する。
※ただし優先順位は **excerpt の明示 > この既定**。excerpt に国籍・舞台・通貨が
書かれている場合は必ず excerpt に従う（例: カダフィやリビアの側近はアラブ系の外見で
描く。「日本円にして◯◯円」とあればその金額だけ ¥ で描く）。
- 人物: excerpt から国籍・出身が読み取れる人物は**その民族的外見**で描く。
  読み取れない場合の既定はロシア/東欧系（"Russian / Eastern European (slavic) features" を明記）。
  無条件に日本人風の顔立ち・日本の学生服・日本のサラリーマンにするのは禁止
- 背景・街並み・室内: excerpt に舞台（国・都市）が明示されていれば**その土地の景観**。
  明示が無い場合の既定はロシア・旧ソ連圏（"Russian setting", "Soviet-era architecture",
  "Moscow cityscape" 等を明記）。無条件に日本の街並み・東京にするのは禁止
- 通貨・金額表現: excerpt に通貨が明示されていれば**その通貨の記号**を使う
  （ルーブル=₽、円=¥、ドル=$）。**1枚に複数の通貨が出る場合は、それぞれの金額に
  正しい記号を対応させる**（ルーブルと円の換算なら ₽ と ¥ を並べる。両方 ¥ や
  両方 ₽ にしない）。通貨の明示が無い金額の既定はルーブル ₽（その場合 ¥ は禁止）
【タイプ別の適用範囲（重要）】
- illustration / realphoto / map: 上記を適用。舞台がロシア（既定含む）のプロンプトは
  末尾に "Russian setting." を含む1文で書き切る。excerpt が別の国を明示する場合は
  その国の設定を末尾に書く（例: "Libyan setting."）
- diagram / chart: **背景は無地**（"plain solid light background" を明記）。
  ロシアの景観・街並みを図解の背景に入れることは**禁止**（読みやすさ優先）。
  適用するのは上記の通貨ルールと、人物アイコンを描く場合の外見のみ。
  末尾の1文は "Clean plain background, no scenery." にする
"""

# zukai-tool/prompter.py【必須ルール】7・8 の写し
TYPE_RULES_JA = """内容に応じてイラストのタッチを変える:
   - illustration: 水彩風 / フラット / 線画 / 切り絵 / 3D風 / コミック風 / ミニマルから最適なものを選ぶ
   - realphoto: **実写風の写真**（photorealistic photograph, documentary quality）。都市・建物・施設・
     インフラ・事件・戦争・人々の生活など物理的シーンをリアルな写真として描く。イラストにしないこと
   - map: 航空写真風（aerial / satellite imagery style）。**地名ラベルは allowed_terms にあるもののみ**、なければラベルなし
   - diagram: 概念図・フロー図（矢印とボックス、3〜5要素まで）
   - chart: 棒グラフ・円グラフ・推移グラフ（要素は3〜5個まで、数値は **allowed_terms にあるもののみ**）
カラフル可（パステル・ビビッド・モノトーンなど自由）"""

PROMPTER_BLOCK_JA = (
    "【スタイル: 図解スタジオと同じ絵（ロシア解体新書・最優先で守ること）】\n"
    + TYPE_RULES_JA + "\n" + WORLDVIEW_ROSHIA_JA.strip()
)

# zukai-tool/generator.py _build_full_prompt の style_hints の写し
STYLE_HINTS_EN = {
    "illustration": (
        "Style: choose the most fitting illustration style for the content "
        "(watercolor, flat, line art, paper-cut, 3D rendered, comic, or minimal). "
    ),
    "realphoto": (
        "Style: PHOTOREALISTIC photograph, documentary / photojournalism quality. "
        "Looks like a real photo taken with a professional camera: natural lighting, "
        "realistic textures, depth of field, true-to-life colors. "
        "Cinematic composition suitable for a documentary video. "
        "Depict the actual physical scene (city, building, facility, infrastructure, "
        "event, war scene, or people's daily life) realistically. "
        "NOT an illustration, NOT a cartoon, NOT a flat graphic — a real photograph. "
    ),
    "map": (
        "Style: aerial photograph / satellite imagery style map. "
        "Show geographical features clearly. "
    ),
    "diagram": (
        "Style: clean conceptual diagram with arrows and 3-5 boxes. "
        "Minimal lines, clear structure, easy to understand at a glance. "
        "BACKGROUND (CRITICAL): plain solid light background (white or a single very light color). "
        "NO scenery, NO cityscape, NO landscape, NO photos or illustrated backdrops behind the diagram. "
    ),
    "chart": (
        "Style: clean chart (bar / pie / line graph) with 3-5 data elements. "
        "BACKGROUND (CRITICAL): plain solid light background (white or a single very light color). "
        "NO scenery, NO cityscape, NO landscape, NO photos or illustrated backdrops behind the chart. "
    ),
}

# 素材スタジオのロシアは、黒い背景の画像を候補に入れない（2026-11-28）。図解スタジオの絵にしても
# この見張りは残すため、配色の指定（淡いグレー）だけを外し、黒・透明の背景を避ける一文だけ渡す。
BACKGROUND_RULE_EN = (
    "Background requirement: keep the backdrop opaque and light enough to read. Never use a black, "
    "near-black or transparent backdrop, including behind the cards and in the margins. "
    "Never print color codes in the image."
)

# 1枚の作り直し・別案の指示（app._build_scene_fix_prompt）で使う短い版
SCENE_FIX_ILLUSTRATION_EN = (
    "Create one clear illustration of the scene. Choose the most fitting illustration style for the "
    "content (watercolor, flat, line art, paper-cut, 3D rendered, comic, or minimal); it may be colorful."
)
SCENE_FIX_WORLD_EN = (
    "Visual world (Russia channel): people whose nationality is not stated have Russian / Eastern "
    "European (slavic) features; places whose country is not stated are in Russia or the former USSR "
    "(Russian setting); amounts without a stated currency use the ruble sign ₽ (never ¥ unless the "
    "sentence says yen). Diagrams and charts use a plain solid light background with no scenery."
)


def is_zukai(style_preset) -> bool:
    return (style_preset or "") == PRESET
