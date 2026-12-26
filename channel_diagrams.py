"""Channel-owned diagrams use the material service's profiles, keys, queue and editor."""
import re
from copy import deepcopy

import material_store as store
from channel_styles import resolve_style, style_choices

MODES = {"single": 1, "pair": 2, "mixed": 2}

# ロシアの標準の図解：図解スタジオと同じ選び方・描き方（russia_diagram.py・2026-12-24）。
# 新しく作る場所は channels.json の diagram_home で決める（"zukai"＝図解スタジオのまま・"materials"＝この素材スタジオ）。
ENGINE = "zukai"
ENGINE_STYLE = "zukai_studio"
ENGINE_HINT_MAX = 10_000  # 「今回の画像の指示」の長さの上限（ふつうの図解は1,500字）
ENGINE_MODES = {"single": 1, "pair": 2, "mixed": 3}  # 1か所あたりの最大の枚数（型違いは2〜3案を AI が決める）


def switched(module):
    """ロシアの標準の図解を、素材スタジオで新しく作るように切り替えたか。"""
    return module.get_channel("roshia").get("diagram_home") == "materials"


def made_here(module, args):
    """ロシアの標準の図解を素材スタジオで作る入口か。切り替える前は、試しの入口（here=1）だけ。"""
    return args.get("here") == "1" or switched(module)


def by_engine(settings):
    """図解スタジオと同じ作り方の回か（回に保存した設定で見分ける）。"""
    return ((settings or {}).get("diagram_options") or {}).get("engine") == ENGINE


def trial(settings):
    """切り替える前に、試しの入口（here=1）から作った回か。スタッフの一覧と、部屋への知らせには出さない。"""
    return by_engine(settings) and bool(settings["diagram_options"].get("trial"))


def overrides(options):
    """図解スタジオと同じ作り方の回にだけ保存する設定。案件の設定（通常モードの画風）は変えない。"""
    if (options or {}).get("engine") != ENGINE:
        return {}
    return dict(provider="gpt-image", type_providers={}, openai_image_model="", openai_quality="medium",
                openai_quality_by_model={}, style_preset="zukai_roshia", worldview_mode=False, worldview_desc="",
                style_lock=False, character_ref="", user_instructions="", skip_decorative=False)


def resolve(module, channel_id, *, project_id="", card="", style_id="", here=False):
    """Resolve a public selection on the server. Never accept profiles or paths from a form.

    最後の値は、ロシアの標準の図解（図解スタジオと同じ作り方）か。
    """
    ch = store.channel(channel_id)
    russia = ch["id"] == "russia"
    if russia and here and not style_id:
        style_id = ENGINE_STYLE  # 画風を指していない入口は、案件に保存した画風によらず標準の図解を作る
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
    # 試しの回は、試しの案件にだけ結び付ける。スタッフの案件に混ざると、題・下書きの一覧・書き出しの番号が変わる
    trying = russia and here and style_id != "sozai_classic" and not switched(module)
    if project and bool(project.get("trial")) != trying:
        project = None
    if project:
        if (project["channel_id"] != ch["id"] or project["source_channel_id"] != ch["source_id"]
                or (card and project_id != "trello-" + card)):
            raise ValueError("別チャンネルの案件です。正しいチャンネルから開き直してください。")
        defaults = deepcopy(project["profile"])
        if style_id and style_id != defaults.get("style_id") and not (russia and style_id == ENGINE_STYLE):
            raise ValueError("保存済みの画風と異なります。案件から開き直してください。")
    else:
        defaults = resolve_style(config, style_id)
    engine = russia and (style_id or defaults.get("style_id")) != "sozai_classic"
    # Until the switch, standard Russian diagrams use the original studio, including existing bookmarks.
    if engine and not here:
        raise ValueError("ロシアの標準図解は従来の図解モードから開いてください。")
    return ch, config, project, defaults, engine


def limits(defaults):
    # まとめて作る枚数の初めの値（max_diagrams）を増やしても、図解モードで一度に頼める上限は変えない
    maximum = max(1, min(200, int(defaults.get("diagram_mode_max") or defaults.get("max_diagrams", 50))))
    return maximum, min(50, maximum)


def unavailable(module, config, defaults, engine=False):
    if engine:
        defaults = dict(defaults, **overrides({"engine": ENGINE}))
    keys = module.resolve_channel_keys(config)
    required = {"gpt-image": "openai", "nanobanana": "gemini"}.get(defaults.get("provider"))
    if not required or not keys.get(required):
        return "このチャンネルの画像生成設定が未接続です。別チャンネルの設定では生成しません。"
    reference = defaults.get("character_ref")
    if reference and not (module.PROJECT_ROOT / reference).is_file():
        return "この画風に必要な参照画像を確認できません。"
    return ""


def setup(module, args):
    before = {}
    if args.get("from"):
        args, before = again(module, args)
    ch, config, project, defaults, engine = resolve(
        module, args.get("channel"), project_id=args.get("project_id", ""),
        card=args.get("card", ""), style_id=args.get("style_id", ""), here=made_here(module, args))
    if engine and project and not before:
        before = previous_chapter(module, project)
    if engine and not before and config.get("diagram_instructions"):
        before = dict(hint=config["diagram_instructions"], usual=True)  # 図解スタジオで毎回貼っていた指示。欄に見せて、書き直せる
    maximum, initial = limits(defaults)
    look = resolve_style(config, ENGINE_STYLE) if engine else defaults
    return dict(ch=ch, project=project, card=args.get("card", ""), title=args.get("title", "")[:160],
                choices=style_choices(config) if not project and ch["id"] != "russia" else [],
                style_id=look.get("style_id", ""), style_name=look.get("style_name") or ch["name"] + "の標準",
                maximum=maximum, initial=initial, unavailable=unavailable(module, config, defaults, engine=engine),
                engine=engine, trial=engine and not switched(module), most=ENGINE_MODES if engine else MODES,
                hint_max=0 if engine else 1500,  # 図解スタジオと同じ作り方では、欄で黙って切らず、長すぎれば始める時に断る
                before=before)


def _used(module, job_id):
    """その回のフォルダーと案件の記録、使った指示と候補の出し方。"""
    folder = module._safe_job_dir(job_id)
    context = (store.read(folder / "material_context.json", {}) or {}) if folder else {}
    settings = context.get("generation_settings") or {}
    options = settings.get("diagram_options") or {}
    return folder, context, options, dict(hint=settings.get("extra_instructions") or "", mode=options.get("candidate_mode"))


def previous_chapter(module, project):
    """同じ案件のいちばん新しい章の、指示と候補の出し方。章ごとに同じ指示を貼り直さなくて済むようにする。"""
    for job_id in reversed(project["jobs"]):
        _, _, options, before = _used(module, job_id)
        if options.get("engine") == ENGINE:
            return dict(before, chapter=True)
    return {}


def again(module, args):
    """前の回（from）の原稿と設定を、作る画面へ引き継ぐ。新しい回として作り、前の回は変えない。"""
    folder, context, options, before = _used(module, args["from"])
    try:
        if options.get("channel") != store.channel(args.get("channel"))["id"]:
            raise ValueError
        text = (folder / "manuscript.txt").read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise ValueError("前の回の原稿と設定を読めませんでした。原稿を入れて、新しく作ってください。") from exc
    project_id = context.get("project_id") or ""
    if project_id and not store.project_file(module.OUTPUT_ROOT, project_id).exists():
        project_id = ""  # 案件だけが後から削除された回。原稿と設定は引き継げる
    return {**{key: args[key] for key in args}, "project_id": project_id, "title": context.get("title") or ""}, dict(
        before, text=text, places=options.get("target_count"))


def readiness(module):
    """Release smoke check. No API calls and no config values in runtime logs."""
    result = []
    for channel in store.CHANNELS:
        try:
            args = {"channel": channel}
            page = setup(module, dict(args, here="1"))  # ロシアは、切り替える前でも標準の図解の用意を見る
            entrances = [dict(args, style_id="sozai_classic")] if channel == "russia" else [
                dict(args, style_id=choice["id"]) for choice in page["choices"]]
            missing = page["unavailable"] or any(setup(module, entrance)["unavailable"] for entrance in entrances)
            state = "setup" if missing else "ready"
        except (KeyError, ValueError, OSError, TypeError):
            state = "invalid"
        result.append(f"{channel}={state}")
    return " ".join(result)


def validate(module, form):
    ch, config, project, defaults, engine = resolve(
        module, form["channel_id"], project_id=form.get("project_id", ""),
        card=form.get("card", ""), style_id=form.get("style_id", ""), here=made_here(module, form))
    if ch["source_id"] != form["channel_id"]:
        raise ValueError("チャンネルを選び直してください。")
    message = unavailable(module, config, defaults, engine=engine)
    if message:
        raise ValueError(message)
    mode = form.get("candidate_mode", "single")
    target = form.get("target_count", "")
    maximum, _ = limits(defaults)
    most = ENGINE_MODES if engine else MODES
    if (mode not in most or not re.fullmatch("[0-9]{1,3}", target)
            or not 1 <= int(target) * most[mode] <= maximum):
        raise ValueError(f"候補を含めて合計{maximum}枚以内にしてください。")
    if store.storage_status(module.OUTPUT_ROOT)["level"] in ("full", "unknown"):
        raise ValueError(store.CAPACITY_ERROR["error"])
    options = dict(target_count=int(target), candidate_mode=mode, map_mode="data",
                   channel=ch["id"], style_id=defaults.get("style_id", ""))
    if engine:
        options.update(engine=ENGINE, style_id=ENGINE_STYLE, **({} if switched(module) else {"trial": True}))
    return project, defaults, options
