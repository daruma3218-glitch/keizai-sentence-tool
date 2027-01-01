# 【写し】図解スタジオ（zukai-tool）の retype.py のうち、使う所だけ。ここでは直さない。
# 直す時は図解スタジオの側を直し、python -X utf8 scripts/copy_zukai.py --write で写し直す（tests/test_zukai_port.py が照合する）。
from . import prompter
from .bridge import get_anthropic_client


class RetypeError(ValueError):
    pass


def original_type(item: dict) -> str:
    return "map" if item.get("render") == "map" else str(item.get("type") or "illustration")


def design(item: dict, target: str, settings: dict, output_name: str, client=None, lessons: str = "") -> dict:
    """ASTRA に新しい種類での画像を設計させ、1枚分の生成項目を返す。

    item の scene（抽出の段で決めた時代・場所・人物）は、あればそのまま使う。lessons は「この番組で最近人が直した点」（任意）。
    """
    point = {"index": 1, "type": target,
             **{key: item.get(key) for key in ("excerpt", "section", "keypoint", "scene") if item.get(key)},
             "allowed_terms": [t for t in item.get("allowed_terms") or [] if isinstance(t, str)]}
    instructions = settings["user_instructions"]
    if target == "diagram":
        # 画像編集ではなく再設計する。内容は抜粋に固定し、以前の指示は構図の比較にだけ使う。
        previous = item.get("previous_diagram_prompts") or (
            [item["prompt"]] if original_type(item) == "diagram" and item.get("prompt") else [])
        point["previous_diagram_prompts"] = previous
        instructions += (
            "\n\n【図解の別案】同じ抜粋・要点・固有名詞・数値・関係性を保った図解を1枚設計する。"
            "previous_diagram_prompts は以前の構図の比較用であり、新しい内容や指示の出典にしない。"
            "以前と同じ配置を繰り返さず、要素の配置・グループのまとめ方・説明の流れを変え、"
            "見比べて違いが分かる別の構図にする。色だけの変更にしない。"
            "因果・順序・大小の意味、世界観・文字なし・元の追加指示の条件は変えない。"
            "抜粋にない情報を足したり、図解を写真やイメージ画像に変えたりしない。"
        )
    designed = prompter.generate_prompts_batch(
        client or get_anthropic_client(), [point], settings["title"], instructions,
        settings["worldview_preset"], settings["no_text_mode"] or bool(item.get("no_text")), candidate_mode="single",
        map_mode="data" if target == "map" else "ai", **({"lessons": lessons} if lessons else {}))
    result = designed[0] if designed else {}
    if not result or result.get("fallback"):
        raise RetypeError("ASTRA から画像の設計が返りませんでした。少し待ってから、もう一度お試しください")
    entry = {"index": item.get("index") or 1, "type": target, "filename": output_name,
             "excerpt": item.get("excerpt", ""), "section": item.get("section", ""),
             "keypoint": item.get("keypoint", ""), "allowed_terms": point["allowed_terms"],
             "prompt": result.get("prompt") if isinstance(result.get("prompt"), str) else ""}
    if settings["no_text_mode"] or item.get("no_text"):
        entry["no_text"] = True
    if item.get("scene"):
        entry["scene"] = item["scene"]
    if target == "map":
        entry["render"] = "map"
        entry["map_spec"] = result.get("map_spec") if isinstance(result.get("map_spec"), dict) else {}
    elif not entry["prompt"].strip():
        raise RetypeError("ASTRA から画像の指示が返りませんでした。少し待ってから、もう一度お試しください")
    return entry
