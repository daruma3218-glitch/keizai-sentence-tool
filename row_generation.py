"""場面の記録の決まり。画像を付けない場面の見分けと、人が直した場面に付ける印。"""

# 写真の出典の欄。写真を AI の絵やグラフに替えた時・別の写真を選んだ時に空にする
NO_PHOTO = dict.fromkeys(("web_source_url", "web_source_title", "web_source_type", "web_thumb_url", "web_local_file", "web_topic",
                          "web_note", "web_material_type", "license", "attribution", "commons_page_url", "web_picked"), "")


def shows_photo(row):
    """いまの画像が Web の写真か（参考のページを添えただけの AI の絵は含まない）。"""
    row = row or {}
    return (row.get("route") == "web_photo" or row.get("engine") == "web"
            or bool(row.get("web_picked") and row.get("filename") == row.get("web_local_file")))


def by_hand(row, route="", **fields):
    """人が作り直した・選び直した1枚に付ける記録（2026-12-24）。

    hand_fixed：止まった回の続きを作る時に、前の絵や写真へ戻したり、自動で描き直したりしない印。
    前の写真の出典を新しい絵に付けたままにせず、前の絵の見直しの結果も新しい絵の結果に見せない。
    """
    row = row or {}
    out = {"hand_fixed": True, "limb_checked": False, "web_duplicate_skipped": False,
           "error": "", "verify_issue": False, "verify_status": "", "verify_reason": "", "verify_issue_tags": []}
    if shows_photo(row) or row.get("web_fallback"):
        out.update(NO_PHOTO)
    if route and route != row.get("route"):
        out["web_fallback"] = False
    return {**out, **fields}


def non_image_status(row, prompt=None):
    row = row or {}
    if (row.get("display") in ("hold", "none")
            and not row.get("filename")
            and not row.get("prompt")
            and not (prompt or {}).get("prompt")):
        return row["display"]
    return None


def repair_false_failures(snapshot, prompts):
    """Repair only the known no-prompt regeneration error; retain other fields."""
    targets = {r.get("no"): r for r in prompts}
    repaired = []
    for row in snapshot.get("rows", []):
        status = non_image_status(row, targets.get(row.get("no")))
        expected = (f"№{row.get('no')} のAI生成用プロンプトが見つかりません"
                    "（chart/map は数値・地名のある文のみ再生成可）")
        # _mark_regen_failed also sets verify_issue=True. Clear that synthetic
        # flag only when there is no independent image-review verdict to keep.
        if (status and row.get("status") == "failed"
                and row.get("error") == expected
                and not row.get("verify_reason") and not row.get("verify_status")
                and not row.get("verify_issue_tags")):
            row.update(status=status, error="")
            if "verify_issue" in row:
                row["verify_issue"] = False
            repaired.append(row["no"])
    return repaired
