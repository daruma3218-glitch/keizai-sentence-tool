"""Channel-owned diagrams use the material service's profiles, keys, queue and editor."""
import re
from copy import deepcopy

import material_store as store
from channel_styles import resolve_style, style_choices

MODES = {"single": 1, "pair": 2, "mixed": 2}


def resolve(module, channel_id, *, project_id="", card="", style_id=""):
    """Resolve a public selection on the server. Never accept profiles or paths from a form."""
    ch = store.channel(channel_id)
    config = module.get_channel(ch["source_id"])
    if config["id"] != ch["source_id"]:
        raise ValueError("チャンネルの生成設定が見つかりません。")
    if card and not re.fullmatch("[A-Za-z0-9]{8}", card):
        raise ValueError("案件カードを確認してください。")
    if not project_id and card:
        candidate = "trello-" + card
        if store.project_file(module.OUTPUT_ROOT, candidate).exists():
            project_id = candidate
    project = store.get_project(module.OUTPUT_ROOT, project_id) if project_id else None
    if project:
        if (project["channel_id"] != ch["id"] or project["source_channel_id"] != ch["source_id"]
                or (card and project_id != "trello-" + card)):
            raise ValueError("別チャンネルの案件です。正しいチャンネルから開き直してください。")
        defaults = deepcopy(project["profile"])
        if style_id and style_id != defaults.get("style_id"):
            raise ValueError("保存済みの画風と異なります。案件から開き直してください。")
    else:
        defaults = resolve_style(config, style_id)
    # Standard Russian diagrams continue to use the original studio, including existing bookmarks.
    if ch["id"] == "russia" and defaults.get("style_id") != "sozai_classic":
        raise ValueError("ロシアの標準図解は従来の図解モードから開いてください。")
    return ch, config, project, defaults


def limits(defaults):
    maximum = max(1, min(200, int(defaults.get("max_diagrams", 50))))
    return maximum, min(50, maximum)


def unavailable(module, config, defaults):
    keys = module.resolve_channel_keys(config)
    required = {"gpt-image": "openai", "nanobanana": "gemini"}.get(defaults.get("provider"))
    if not required or not keys.get(required):
        return "このチャンネルの画像生成設定が未接続です。別チャンネルの設定では生成しません。"
    reference = defaults.get("character_ref")
    if reference and not (module.PROJECT_ROOT / reference).is_file():
        return "この画風に必要な参照画像を確認できません。"
    return ""


def setup(module, args):
    ch, config, project, defaults = resolve(
        module, args.get("channel"), project_id=args.get("project_id", ""),
        card=args.get("card", ""), style_id=args.get("style_id", ""))
    maximum, initial = limits(defaults)
    return dict(ch=ch, project=project, card=args.get("card", ""), title=args.get("title", "")[:160],
                choices=style_choices(config) if not project and ch["id"] != "russia" else [],
                style_id=defaults.get("style_id", ""), style_name=defaults.get("style_name") or ch["name"] + "の標準",
                maximum=maximum, initial=initial, unavailable=unavailable(module, config, defaults))


def readiness(module):
    """Release smoke check. No API calls and no config values in runtime logs."""
    result = []
    for channel in store.CHANNELS:
        try:
            args = {"channel": channel}
            if channel == "russia":
                args["style_id"] = "sozai_classic"
            page = setup(module, args)
            missing = page["unavailable"] or any(
                setup(module, dict(args, style_id=choice["id"]))["unavailable"]
                for choice in page["choices"])
            state = "setup" if missing else "ready"
        except (KeyError, ValueError, OSError, TypeError):
            state = "invalid"
        result.append(f"{channel}={state}")
    return " ".join(result)


def validate(module, form):
    ch, config, project, defaults = resolve(
        module, form["channel_id"], project_id=form.get("project_id", ""),
        card=form.get("card", ""), style_id=form.get("style_id", ""))
    if ch["source_id"] != form["channel_id"]:
        raise ValueError("チャンネルを選び直してください。")
    message = unavailable(module, config, defaults)
    if message:
        raise ValueError(message)
    mode = form.get("candidate_mode", "single")
    target = form.get("target_count", "")
    maximum, _ = limits(defaults)
    if (mode not in MODES or not re.fullmatch("[0-9]{1,3}", target)
            or not 1 <= int(target) * MODES[mode] <= maximum):
        raise ValueError(f"候補を含めて合計{maximum}枚以内にしてください。")
    if store.storage_status(module.OUTPUT_ROOT)["level"] in ("full", "unknown"):
        raise ValueError(store.CAPACITY_ERROR["error"])
    options = dict(target_count=int(target), candidate_mode=mode, map_mode="data",
                   channel=ch["id"], style_id=defaults.get("style_id", ""))
    return project, defaults, options
