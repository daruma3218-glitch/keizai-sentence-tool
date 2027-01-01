"""Read-only index of studio projects and pre-existing sentence jobs."""
from datetime import datetime, timedelta, timezone

import channel_access
import channel_diagrams
import first_use
import material_store as store
import production_history

JST = timezone(timedelta(hours=9))
STATUS = {
    "queued": ("順番待ち", "queued"),
    "running": ("制作中", "working"),
    "completed": ("生成完了", "done"),
    "error": ("処理エラー", "error"),
    "failed": ("生成失敗", "error"),
    "interrupted": ("中断", "attention"),
    "cancelled": ("停止済み", "neutral"),
    "unknown": ("状態不明", "neutral"),
}


def _read(path, issues):
    try:
        data = store.read(path, {})
        if not isinstance(data, dict):
            raise ValueError("Unexpected snapshot")
        return data
    except (OSError, ValueError):
        issues.add(str(path))
        return {}


def _stamp(records, paths):
    stamps = []
    for record in records:
        for key in ("updated_at", "created_at"):
            try:
                value = datetime.fromisoformat(record[key].replace("Z", "+00:00"))
                stamps.append(value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp())
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                pass
    if stamps:
        return max(stamps)
    for path in paths:
        try:
            stamps.append(path.stat().st_mtime)
        except OSError:
            pass
    return max(stamps, default=0)


def _adoption(folder, issues):
    """素材選びの記録の要点（更新の時刻・採用の数・最初の絵のまま使えた数）。変わっていない回は、読み直さない。"""
    try:
        return first_use.summary(folder)
    except (OSError, ValueError):
        issues.add(str(folder / "material_library.json"))
        return {}


def _number(value):
    try:
        return max(0, int(value))
    except (ValueError, TypeError, OverflowError):
        return 0


def index(module, channel_id, trials=False):
    """Do not bind legacy jobs, copy images, or start generation while browsing.

    試しの入口から作った図解の回は、trials=True の時だけ並べる（スタッフの一覧には出さない）。
    """
    issues, projects, jobs = set(), [], []
    project_for_job = {}
    for path in (module.OUTPUT_ROOT / "material_projects").glob("*.json"):
        project = _read(path, issues)
        if project.get("channel_id") != channel_id:
            continue
        project_id = project.get("project_id", "")
        if not isinstance(project_id, str) or not store.ID.fullmatch(project_id):
            issues.add(str(path))
            continue
        ids = project.get("jobs", [])
        ids = ids if isinstance(ids, list) else []
        project = {"project_id": project_id, "title": project.get("title") or "名称未設定の案件",
                   "source_channel_id": store.channel(channel_id)["source_id"],
                   "trello_url": project.get("trello_url", ""),
                   "created_at": project.get("created_at", ""), "trial": bool(project.get("trial")),
                   "jobs": [item for item in ids if isinstance(item, str) and store.ID.fullmatch(item)]}
        projects.append(project)
        for job_id in project["jobs"]:
            project_for_job[job_id] = project

    counted = []  # 最初の絵のまま使えた割合の表に出す回
    folders = module.OUTPUT_DIR.iterdir() if module.OUTPUT_DIR.exists() else []
    for folder in folders:
        if not folder.is_dir() or not store.ID.fullmatch(folder.name) or folder.is_symlink():
            continue
        retired = production_history.retired(folder)
        # 公開後に画像を片付けた回は、一覧には出さない。割合の表にだけ残す（比べる元の数が、後から変わらないように）
        if retired and not (channel_id in first_use.BEFORE and _adoption(folder, set()).get("use")):
            continue
        paths = [folder / name for name in ("job.json", "manifest.json", "material_context.json")]
        state, manifest, context = [_read(path, set() if retired else issues) for path in paths]
        if manifest.get("tool") == "scene_fix" or folder.name.startswith("scene_fix_"):
            continue
        project = project_for_job.get(folder.name, {})
        source = (context.get("channel_id") or context.get("source_channel_id") or
                  manifest.get("channel_id") or state.get("channel_id") or project.get("source_channel_id"))
        if not isinstance(source, str) or store.ALIASES.get(source, source) != channel_id:
            continue
        if not (state or manifest or context):
            issues.add(str(folder))
            continue
        if not channel_access.may_job(module, folder.name):  # 記録のチャンネルが食い違う回
            continue
        adoption = _adoption(folder, issues)
        updated = _stamp((state, manifest, context, adoption, project), [*paths, folder / "material_library.json"])
        status = state.get("status") or ("completed" if manifest else "unknown")
        if not isinstance(status, str):
            status = "unknown"
        label, tone = STATUS.get(status, STATUS["unknown"])
        # A broken state must not be inferred as complete from an older manifest.
        if str(paths[0]) in issues:
            status, label, tone = "unknown", *STATUS["unknown"]
        completed = status == "completed"
        item = {"id": folder.name, "diagram": bool(state.get("diagram_options") or manifest.get("diagram_options")),
                "trial": channel_diagrams.trial(state) or channel_diagrams.trial(manifest),
                "href": ("/production-history/" if retired else "/materials/jobs/" if completed else "/progress/") + folder.name}
        title, item["own_title"] = store.job_titles(context, manifest, state, project)
        item["title"] = title or folder.name
        if not item["trial"]:
            counted.append({**item, "use": adoption.get("use"), "unread": adoption.get("unread")})
        if retired:
            continue
        resumable = (status in {"error", "failed", "interrupted", "cancelled"}
                     and not paths[1].exists() and (folder / "manuscript.txt").is_file()
                     and str(paths[0]) not in issues)
        jobs.append({
            **item, "by_chapter": channel_diagrams.by_engine(state) or channel_diagrams.by_engine(manifest),
            "status": status, "status_label": label, "tone": tone,
            "bucket": "completed" if completed else "unfinished",
            "generated": _number(manifest.get("generated", state.get("generated", 0))),
            "total": _number(manifest.get("total_sentences", state.get("total_sentences", 0))),
            "selected": adoption.get("selected", 0), "resumable": resumable,
            "source_label": ("図解モード" if item["diagram"] else "素材スタジオ" if context or project else "従来のセンテンス"),
            "action": "素材選びを続ける →" if completed else "進捗・素材を見る →",
            "updated": updated,
            "date": datetime.fromtimestamp(updated, JST).strftime("%Y/%m/%d %H:%M") if updated else "日時不明",
            "project_id": project.get("project_id") or context.get("project_id", ""),
            "trello_url": project.get("trello_url") or context.get("trello_url", ""),
        })
    jobs.sort(key=lambda item: (item["updated"], item["id"]), reverse=True)
    present = {item["id"] for item in jobs}
    drafts = []
    for project in projects:
        if not present.intersection(project["jobs"]) and (trials or not project["trial"]):
            drafts.append({**project, "missing_jobs": bool(project["jobs"]),
                           "removable": not store.jobs_left(module.OUTPUT_ROOT, project["jobs"])})
    if not trials:
        jobs = [item for item in jobs if not item["trial"]]
    drafts.sort(key=lambda item: item["created_at"], reverse=True)
    return {"jobs": jobs, "drafts": drafts, "warning": bool(issues), "first_use": first_use.table(channel_id, counted),
            "unfinished": sum(item["bucket"] == "unfinished" for item in jobs),
            "completed": sum(item["bucket"] == "completed" for item in jobs)}


def of_project(history, project_id):
    """1つの案件の制作だけに絞った履歴。該当が無ければ None。"""
    jobs = [item for item in history["jobs"] if project_id and item["project_id"] == project_id]
    return dict(history, jobs=jobs, drafts=[], title=jobs[0]["title"],
                unfinished=sum(item["bucket"] == "unfinished" for item in jobs),
                completed=sum(item["bucket"] == "completed" for item in jobs)) if jobs else None


def _started(job_id):
    """回の番号（サーバーの時刻）から、作り始めた日時（日本時間）。"""
    try:
        at = datetime.strptime(job_id[:15], "%Y%m%d_%H%M%S").astimezone(JST)
    except ValueError:
        return ""
    return f"{at.month}/{at.day} {at:%H:%M}"


def _adopted(manifest, library):
    """採用した場面の数。素材選びの画面の上と同じく、「素材なし」「保留」の場面は数えない。"""
    library = {"display": {}, "selections": {}, **library}  # まだ素材選びを開いていない回には、記録が無い
    try:
        needed = [str(row["no"]) for row in manifest.get("rows") or [] if store.display_mode(row, library) == "image"]
        return f"採用 {sum(bool(library['selections'].get(no)) for no in needed)}/{len(needed)}"
    except (AttributeError, KeyError, TypeError):  # 壊れた記録で、この画面まで開けなくしない
        return "採用 不明"


def chapters(module, project_id):
    """同じ案件で、章ごとに作った図解の回（作った順）。素材選びの画面から、ほかの章へ移るために使う。"""
    try:
        jobs = store.get_project(module.OUTPUT_ROOT, project_id)["jobs"]
    except (ValueError, OSError, KeyError):
        return []
    found = []
    for job_id in jobs:
        folder = module._safe_job_dir(job_id)
        if not folder or not folder.is_dir() or production_history.retired(folder):
            continue
        state, manifest, library = [_read(folder / name, set()) for name in ("job.json", "manifest.json", "material_library.json")]
        if channel_diagrams.by_engine(state):
            title, own_title = store.job_titles(manifest, state)
            done = state.get("status") == "completed"
            found.append({"id": job_id, "title": own_title or title or job_id, "started": _started(job_id),
                          # 同じ章を作り直した回は同じ題になる。どれが使っている回かを、日時と採用の数で見分ける
                          "state": _adopted(manifest, library) if done
                          else STATUS.get(state.get("status"), STATUS["unknown"])[0],
                          "href": ("/materials/jobs/" if done else "/progress/") + job_id})
    return found
