# 【写し】図解スタジオ（zukai-tool）の generator.py のうち、使う所だけ。ここでは直さない。
# 直す時は図解スタジオの側を直し、python -X utf8 scripts/copy_zukai.py --write で写し直す（tests/test_zukai_port.py が照合する）。
from typing import Optional


PHOTO_SIZE = "1536x864"
FALLBACK_NOTE = "AIの設計が返らなかったため、抜粋だけの簡単な指示で描いた絵です。内容を確かめ、合わない時は作り直してください。"


def image_filename(index: int, variant: str = "") -> str:
    """1案なら従来の diagram_004.png、複数案なら diagram_004_a.png。"""
    return f"diagram_{index:03d}_{variant}.png" if variant else f"diagram_{index:03d}.png"


def _build_full_prompt(
    user_prompt: str,
    prompt_type: str = "illustration",
    allowed_terms: Optional[list] = None,
    no_text: bool = False,
) -> str:
    """画像生成用のシステム接頭辞を付与

    allowed_terms には「画像内に入れて良い日本語の語句」のホワイトリストを渡す。
    リストに無い文字・ラベル・数値はすべて画像から除外するよう AI に厳格指示する。
    設計の段で組み立て終えた指示（prompter.BRIEF_MARK で始まる文）は、決まりの文を足さずにそのまま渡す。
    """
    if user_prompt.startswith("FINAL PICTURE BRIEF"):
        return user_prompt
    style_hints = {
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
    style = style_hints.get(prompt_type, style_hints["illustration"])

    # 画像内テキストのホワイトリスト指示（最重要）
    terms = [t for t in (allowed_terms or []) if isinstance(t, str) and t.strip()]
    if no_text:
        # 文字なし版（テロップ用）: allowed_terms や実写風の看板ルールより優先して全文字を禁止
        text_policy = (
            "*** TEXT POLICY (CRITICAL — TELOP MODE: ABSOLUTELY NO TEXT) ***\n"
            "- This image must contain NO readable text of ANY kind, in ANY language:\n"
            "  no labels, numbers, captions, titles, annotations, or watermarks.\n"
            "- Do NOT render the allowed terms either — text is fully disabled for this job.\n"
            "- For realistic photos: avoid signage-heavy compositions; any incidental signage,\n"
            "  billboards, or street signs must be too small, angled, or blurred to read (illegible).\n"
        )
    elif prompt_type == "realphoto":
        # 実写写真は「現地のリアルな看板・標識」が映える。日本語ラベルは載せない。
        text_policy = (
            "*** TEXT POLICY for a REALISTIC PHOTO (CRITICAL) ***\n"
            "- Do NOT add Japanese text, informational labels, captions, titles, or annotations.\n"
            "- Any signage, shop signs, street signs, billboards, or text that naturally appears "
            "in the scene MUST be in the LOCAL LANGUAGE of the depicted real-world location "
            "(e.g., Russian / Cyrillic for a scene in Russia or the USSR; the local language "
            "for other countries). NEVER use Japanese on signs in a foreign scene.\n"
            "- Keep such incidental text minimal and natural, like in a real documentary photo.\n"
        )
    elif terms:
        terms_str = ", ".join(terms)
        text_policy = (
            "*** TEXT POLICY (CRITICAL — VIOLATION IS UNACCEPTABLE) ***\n"
            f"- The ONLY Japanese text/labels/numbers allowed in this image are EXACTLY these: {terms_str}\n"
            "- DO NOT invent or add ANY other text, labels, place names, numbers, captions, or annotations.\n"
            "- DO NOT translate or paraphrase the allowed terms; render them character-for-character.\n"
            "- DO NOT include English text of any kind.\n"
            "- If unsure whether a piece of text is in the allowed list, OMIT it.\n"
            "- DO NOT add any title text or heading at the top of the image.\n"
        )
    else:
        text_policy = (
            "*** TEXT POLICY (CRITICAL) ***\n"
            "- NO text in this image. Purely visual representation only.\n"
            "- DO NOT add any labels, numbers, place names, captions, or annotations.\n"
            "- DO NOT include any Japanese or English text.\n"
            "- DO NOT add any title text or heading.\n"
        )

    composition = (
        "- COMPOSITION: Fill the entire 16:9 frame edge to edge with one continuous photograph. "
        "Extend the actual scenery to all four edges. No side bars, letterboxing, frames or blank margins.\n"
        "  Keep faces, hands and key objects within the central 80% of the picture.\n"
    ) if prompt_type == "realphoto" else (
        "- COMPOSITION (CRITICAL): The ENTIRE subject/diagram/figure MUST be fully visible inside the frame.\n"
        "  Keep a generous safe margin (at least 10% padding) around all edges, especially top and bottom.\n"
        "  Do NOT let any part of the figure, text, icon, or chart touch or extend beyond the edges.\n"
        "  Zoom out / use a wider view so nothing is cropped or cut off.\n"
        "- Center the main content with comfortable empty space around it.\n"
    )
    common = (
        "OTHER REQUIREMENTS:\n"
        "- 16:9 landscape aspect ratio for video presentation (WIDE, not square, not tall).\n"
        f"{composition}"
        "- Simple, clear, professional. Avoid clutter.\n"
    )
    return f"{style}\n{text_policy}{common}\nContent to visualize:\n{user_prompt}"
