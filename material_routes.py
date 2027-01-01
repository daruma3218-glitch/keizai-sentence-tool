"""Authenticated studio entry and immutable candidate selection."""
import csv
import errno
import hashlib
import io
import json
import logging
import re
import secrets
import tempfile
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, urlencode

from flask import Blueprint, Response, jsonify, redirect, render_template, request, send_file, session
from PIL import Image, ImageOps

import board_edit
import edit_brief
import layout_check
import material_autoreview
import material_citations
import material_store as store
import channel_access
import cloudflare_access
import trello_source as trello_source_reader
import material_comments
import material_flag_review
import material_history
import production_history
import restart_followup
import image_errors
import material_diagram
import channel_diagrams
import material_photo
import material_text
import material_web_photo
import material_review
import material_restage
import io_rescue
import material_views
import material_regions
import russia_diagram
import russia_materials
import scene_plan
from character_refs import edit_subject
from channel_styles import resolve_style, style_choices
from safe_images import open_image
from image_memory import REQUEST_CAPACITY, image_slot
from image_files import STORAGE_FULL, without_mark

PLAN_PATIENCE = 120  # 1場面の設計を待つ上限（秒）。間に合わなければ、設計なしの頼み方で描く
IMAGE_SLOTS = threading.BoundedSemaphore(REQUEST_CAPACITY)
ACTIVE = {}
# Gunicorn has eight threads. Even many open lists must leave room for edits
# and health probes while the single memory-heavy image slot is occupied.
_CARD_SLOTS = threading.BoundedSemaphore(4)
_INDEX_LOCK = threading.Lock()


class _CardBusy(Exception):
    pass


def release_note(d):
    """公開済みと分かった回の、公開日と絵を片付ける日。記録を読めなくても、制作の画面は開けるようにする。"""
    try:
        return {} if production_history.pinned(d) else production_history.link_info(d)
    except (ValueError, KeyError, TypeError, OSError):
        return {}


class VariantFailed(ValueError):
    """画像 AI が描けなかった。画面にそのまま出してよい短い理由。"""


KEPT = "元の画像と採用は、そのままです。"


def variant_error(exc):
    """候補づくりが失敗した理由（記録と画面の両方に使う）。中の細かい例外の文は出さず、ログにだけ種類を残す。"""
    if isinstance(exc, OSError) and exc.errno in store.NO_SPACE:
        return STORAGE_FULL
    if isinstance(exc, (VariantFailed, material_photo.PhotoError, material_regions.RegionEditError, russia_materials.MapUnavailable,
                        material_web_photo.PhotoUnavailable, russia_materials.BlackBackground, russia_diagram.SceneFailed)):
        return str(exc)
    logging.warning("A variant could not be made: %s", type(exc).__name__)
    return image_errors.GENERIC


def undrawn(state):
    """完了した回の、描けなかった画像AIの絵の数。同じ設計のまま、足りない絵だけを描ける（図解スタジオの「未生成分だけ再生成」）。"""
    return state.get("ai_missing") or 0 if state.get("status") == "completed" else 0


def last_failures(lib):
    """最後の候補づくりが失敗したままの場面（1日以内）。理由と、打った指示を返す。

    以前は失敗すると理由も指示の文も画面に残らず、同じ文を打ち直していた（2026-12-23）。
    """
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    notes, last = lib.get("production_instructions") or {}, {}
    for key, op in lib["requests"].items():
        no = str(op.get("no") or "")
        if no and op.get("kind") != "auto_fix" and (no not in last or op.get("started_at", "") >= last[no][1].get("started_at", "")):
            last[no] = key, op
    found = {}
    for no, (key, op) in last.items():
        at = op.get("finished_at") or op.get("started_at", "")
        if op.get("status") != "failed" or at < since:
            continue
        note = notes.get(key) or {}
        found[no] = {"request_id": key, "kind": op.get("kind"), "at": at, "instruction": note.get("input", ""),
                     "candidate_id": note.get("picked") or note.get("source", ""), "edit_base": "first" if note.get("steps") else "",
                     "regions": note.get("regions") or [], "preset": op.get("preset", ""), "target_type": op.get("target_type", ""),
                     "error": op.get("error") or ("サーバーの再起動で途中で止まりました。もう一度お試しください。"
                                                  if op.get("interrupted") else image_errors.GENERIC)}
    return found


@lru_cache(maxsize=4)
def _asset_index(d, inode, mtime_ns, size):
    """Only retain asset references. JSON saves replace the file atomically."""
    lib = store.load_library(d)
    return {item["id"]: (item["filename"], item["sha256"])
            for items in lib["candidates"].values() for item in items}


def _asset_reference(d, candidate_id):
    # Serialize cold reads, not image conversion. A changed or removed library
    # must take effect before a previously cached image can be revalidated.
    with _INDEX_LOCK:
        try:
            st = (d / "material_library.json").stat()
        except FileNotFoundError:
            return None
        return _asset_index(d, st.st_ino, st.st_mtime_ns, st.st_size).get(candidate_id)


@lru_cache(maxsize=48)
def _card_image(path, size, mtime_ns, digest):
    """Bound the cache to 6 MiB of encoded data. Never store previews on the job disk."""
    if size <= 32 * 1024:
        return None
    if not _CARD_SLOTS.acquire(blocking=False):
        raise _CardBusy  # lru_cache must not remember temporary overload.
    try:
        with image_slot(), open_image(path) as image:
            if image.width * image.height > 6_000_000 or getattr(image, "is_animated", False):
                return None
            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
            ImageOps.exif_transpose(image, in_place=True)
            out = io.BytesIO()
            image.save(out, format="WEBP", quality=85, method=2)
            if out.tell() < size and out.tell() <= 128 * 1024:
                return out.getvalue()
    except (OSError, ValueError, KeyError, Image.DecompressionBombError):
        pass  # The original asset remains usable even when a decoder cannot build a preview.
    finally:
        _CARD_SLOTS.release()
    return None


def current_library(d):
    # One serving worker owns all variant threads. Registration and ACTIVE
    # updates hold the same lock. A full disk can prevent even the failure
    # receipt being written. Present that request as interrupted on reload,
    # and persist the correction with the next variant, never from a GET.
    with store.LOCK:
        lib = store.load_library(d)
        for key, op in lib["requests"].items():
            if op.get("status") == "running" and op.get("no") and ACTIVE.get((d.name, str(op["no"]))) != key:
                op.update(status="failed", interrupted=True)
        return lib


def register(module):
    bp = Blueprint("materials", __name__)
    image_activity = {"count": 0}
    # ロシアの標準の図解を、素材スタジオで新しく作るか（channels.json の diagram_home）。入口のリンクと案内が変わる
    module.app.jinja_env.globals["russia_diagrams_here"] = lambda: channel_diagrams.switched(module)

    @module.app.before_request
    def track_image_work():
        path = request.path
        if request.method == "POST" and (path.startswith("/api/regenerate/") or path == "/api/scene-fix"
                or path.startswith("/api/scene-fix/") and path.endswith("/revise")
                or path.startswith("/api/material-jobs/") and path.endswith("/variant")):
            with store.LOCK:
                image_activity["count"] += 1
            request.environ["material.image_work"] = True

    @module.app.teardown_request
    def finish_image_work(error):
        if request.environ.pop("material.image_work", False):
            with store.LOCK:
                image_activity["count"] -= 1

    def board_snapshot():
        guard = getattr(module, "_deploy_guard", None)
        with store.LOCK:
            count = image_activity["count"]
        stopped = [dict(row, message=channel_access.plain(row.get("message", "")))
                   for row in restart_followup.stopped_jobs(module, visible=lambda job_id: channel_access.may_job(module, job_id))]
        return {**module.generation_board(), "stopped": stopped,
                "other_operations": count, "storage": store.storage_status(module.OUTPUT_ROOT),
                "accepting": guard.intake_open() if guard else True}

    def token():
        if not session.get("material_csrf"):
            session["material_csrf"] = secrets.token_urlsafe(32)
        return session["material_csrf"]

    @bp.before_request
    def protect_write():
        if module.APP_PASSWORD and not session.get("authenticated") and request.path.startswith("/api/"):
            return jsonify(error="ログインし直してください"), 401
        if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
            expected = session.get("material_csrf", "")
            received = request.headers.get("X-Material-CSRF", "")
            if not expected or not secrets.compare_digest(expected, received):
                return jsonify(error="画面を再読み込みして操作してください"), 403

    @bp.errorhandler(ValueError)
    def bad_input(error):
        return jsonify(error=str(error)), 409

    def job(job_id):
        path = module._safe_job_dir(job_id)
        if not path or not path.is_dir():
            raise ValueError("制作データが見つかりません")
        return path

    def profile(canonical):
        ch = store.channel(canonical)
        return module.get_channel(ch["source_id"])

    def channels():
        result = []
        for ch in store.CHANNELS.values():
            if not channel_access.may(ch["id"]):
                continue
            config = profile(ch["id"])
            keys = module.resolve_channel_keys(config)
            result.append({**ch, "ready": bool(keys["openai"] or keys["gemini"]),
                           "styles": style_choices(config)})
        return result

    @bp.route("/materials")
    @module.login_required
    def home():
        selected = request.args.get("channel")
        selected = store.channel(selected)["id"] if selected else None
        card = store.card_url(request.args.get("trello", ""))
        if card and selected:
            project = store.read(store.project_file(module.OUTPUT_ROOT, "trello-" + card.rsplit("/", 1)[1]))
            if project:
                if project["channel_id"] != selected:
                    raise ValueError("このカードは別チャンネルの案件です")
                history = material_history.index(module, selected)
                mine = [j for j in history["jobs"] if j["project_id"] == project["project_id"]]
                if sum(j["by_chapter"] for j in mine) > 1:
                    # 1本を章ごとに作る図解は、回がいくつも並ぶ。最後の1つへ飛ばさず、この案件の一覧を出す
                    return redirect("/materials?channel=" + selected + "&project=" + project["project_id"] + "#production-history")
                return redirect(mine[0]["href"] if mine else
                                "/?channel_id=" + project["source_channel_id"] + "&project_id=" + project["project_id"])
        history = material_history.index(module, selected) if selected else None
        only = material_history.of_project(history, request.args.get("project", "")) if selected else None
        return render_template("materials.html", channels=channels(), selected=selected,
                               history=only or history, only=only, csrf=token(),
                               board=board_snapshot(),
                               prefill_title=request.args.get("title", "")[:160],
                               prefill_trello=card)

    @bp.get("/materials/diagram")
    @bp.get("/materials/diagram/history")
    @bp.get("/materials/diagram/jobs/<diagram_id>")
    @module.login_required
    def diagram(diagram_id=None):
        if "channel" in request.args:
            if diagram_id is not None or "retry" in request.args:
                raise ValueError("図解の履歴から案件を選んでください。")
            if (request.args.get("channel") != "russia" or request.args.get("style_id") == "sozai_classic"
                    or channel_diagrams.made_here(module, request.args)):
                page = channel_diagrams.setup(module, request.args)
                # 切り替えた後も、試しの入口（here=1）を開けば、試しの回が見つかるようにする
                history = material_history.index(module, page["ch"]["id"], trials=page["trial"] or request.args.get("here") == "1")
                return render_template("channel_diagram.html", **page, csrf=token(), board=board_snapshot(),
                                       history_only=request.path.endswith("/history"),
                                       # ロシアは作り方が2つある。同じ作り方の回だけを並べる
                                       jobs=[j for j in history["jobs"] if j["diagram"] and j["by_chapter"] == page["engine"]]), 200, {
                                           "Cache-Control": "private, no-store"}
        elif (channel_diagrams.switched(module) and "retry" not in request.args
              and request.path.rstrip("/") == "/materials/diagram"):
            # 切り替えた後は、前からのリンク（案件カードの「図解を作る」など）も素材スタジオの入口へ。以前の図解は今までどおり開ける
            return redirect("/materials/diagram?" + urlencode({"channel": "russia", **{
                key: request.args[key] for key in ("card", "title", "project_id") if request.args.get(key)}}))
        return material_diagram.workspace(diagram_id)

    @bp.route("/api/material-trello-source")
    @bp.route("/api/material-projects/<project_id>/trello-source")
    @module.login_required
    def trello_source(project_id=None):
        """ハブの案件から開いた時、カードにある原稿の本文を読む（画面の原稿欄に入れるだけ・生成はしない）。

        素材スタジオに案件がまだ無いカードは、チャンネルとカードの番号で読む。
        """
        import cloudflare_access
        import trello_source as reader
        project = store.get_project(module.OUTPUT_ROOT, project_id) if project_id else {
            "channel_id": store.channel(request.args.get("channel"))["id"],
            "trello_url": "https://trello.com/c/" + request.args.get("card", "")}
        try:
            data = reader.load(project["channel_id"], cloudflare_access.verified_email(request.headers),
                               project.get("trello_url", ""), resource=request.args.get("resource", "")[:500])
            response = jsonify(ok=True, **data)
        except reader.SourceError as exc:
            response = jsonify(ok=False, error=str(exc))
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/api/material-generation-board")
    @module.login_required
    def generation_board():
        response = jsonify(board_snapshot())
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/materials/guide")
    @module.login_required
    def guide():
        channel = store.channel(request.args["channel"]) if request.args.get("channel") else None
        return render_template("material_guide.html", csrf=token(), channel=channel)

    @bp.route("/api/material-jobs/<job_id>/resume", methods=["POST"])
    @module.login_required
    def resume(job_id):
        d = job(job_id)
        # Reuse the existing checkpoint runner, with studio CSRF and click serialization.
        with store.LOCK:
            state = store.read(d / "job.json", {}) or {}
            if not isinstance(state, dict) or not isinstance(state.get("status", ""), str):
                raise ValueError("制作記録を読み込めません。画面を更新して確認してください")
            if state.get("status") not in {"error", "failed", "interrupted", "cancelled"} and not undrawn(state):
                raise ValueError("中断・失敗を確認できたジョブだけ再開できます。画面を更新してください")
            return module.api_resume(job_id)

    @bp.route("/api/material-projects", methods=["POST"])
    @module.login_required
    def create():
        body = request.get_json(silent=True) or {}
        ch = store.channel(body.get("channel_id"))
        result = store.create_project(module.OUTPUT_ROOT, ch["id"], body.get("title", ""),
                                      resolve_style(profile(ch["id"]), body.get("style_id", "")),
                                      body.get("trello_url", ""))
        return jsonify(project=result)

    @bp.route("/api/material-projects/<project_id>")
    @module.login_required
    def project(project_id):
        p = store.get_project(module.OUTPUT_ROOT, project_id)
        progress = []
        for job_id in p["jobs"]:
            d = module._safe_job_dir(job_id)
            if d and d.is_dir() and not production_history.retired(d) and channel_access.may_job(module, job_id):
                h = store.handoff(d, verify=False)
                progress.append({k: h[k] for k in ("context", "status", "ready_for_editing",
                                                  "material_revision", "source_job_status", "missing", "cost")})
        return jsonify(project={k: v for k, v in p.items() if k != "profile"}, jobs=progress)

    @bp.route("/api/material-projects/<project_id>", methods=["DELETE"])
    @module.login_required
    def remove_project(project_id):
        removed = store.remove_project(module.OUTPUT_ROOT, project_id)
        return jsonify(ok=True, project_id=removed["project_id"])

    @bp.route("/materials/jobs/<job_id>")
    @module.login_required
    def library(job_id):
        d = job(job_id)
        context = store.read(d / "material_context.json")
        state = store.read(d / "job.json", {}) or {}
        manifest = store.read(d / "manifest.json", {}) or {}
        source_channel = ((context or {}).get("source_channel_id") or (context or {}).get("channel_id")
                          or manifest.get("channel_id") or state.get("channel_id"))
        ch = store.channel(source_channel)
        from channel_styles import is_suasi_style
        saved = dict((context or {}).get("profile") or {}, **((context or {}).get("generation_settings") or {}))
        title, own_title = store.job_titles(context or {}, manifest, state)
        by_zukai = channel_diagrams.by_engine(saved)
        project_id = (context or {}).get("project_id", "")
        chapters = material_history.chapters(module, project_id) if by_zukai else []
        return render_template("material_library.html", job_id=job_id, channel=ch, csrf=token(),
                               own_title=own_title, chapters=chapters,
                               next_chapter="/materials/diagram?channel=russia&project_id=" + project_id
                               if chapters and channel_diagrams.switched(module) and not channel_diagrams.trial(saved) else "",
                               auto_review=not by_zukai,
                               studio_comments=True, storage=store.storage_status(d),
                               google_sheets_client_id=material_review.google_client_id(),
                               suasi_presenter_enabled=is_suasi_style(saved.get("worldview_desc", "")),
                               region_edit_enabled=not is_suasi_style(saved.get("worldview_desc", "")),
                               realphoto_enabled=saved.get("allow_ai_realphoto", True) is not False,
                               photo_first=bool(saved.get("realphoto_after_photo")),
                               style_name=(resolve_style(profile(ch["id"]), channel_diagrams.ENGINE_STYLE) if by_zukai
                                           else (context or {}).get("profile") or {}).get("style_name", ""),
                               title=title or job_id,
                               release=release_note(d))

    def payload(d):
        lib = current_library(d)
        receipt = store.read(d / "material_last_export.json")
        # 下で候補に「何回直したか」を足す前に比べる（足した後に比べると、直した絵を採用した回はいつも「変更あり」になる）
        changed = bool(receipt and receipt.get("selection_hash") != store.selection_hash(d, lib))
        sources = store.source_rows(d)
        rows = [dict(scene.row, review_status=scene.status)
                for scene in material_review.review_scenes(sources, lib)]
        export_notes = any(note for _, note in store.source_notes(sources, lib).values())
        failures = last_failures(lib)
        flag_history = any(entry.get("action") == material_flag_review.CLEAR for entry in lib["history"])
        for no, items in lib["candidates"].items():
            for item in items:
                if item.get("parent_id") and (steps := store.edit_steps(lib, no, item)) and steps[1]:
                    item["edit_steps"] = len(steps[1])  # 「最初の版から直す」を出せる候補（何回直したか）
        # Do not duplicate prompts in every response and temporary operation receipt.
        # 操作の履歴も画面は使わない（千回ほど操作した回で数百KB）。どちらも保存した記録には残る
        for unused in ("production_instructions", "history", "reviewed_export_notes"):
            lib.pop(unused, None)
        state = store.read(d / "job.json", {}) or {}
        status = state.get("status", "unknown")
        return {"library": lib, "rows": rows, "storage": store.storage_status(d), "failures": failures,
                "flag_history": flag_history, "has_export_notes": export_notes,
                "view_options": material_views.options(),
                "context": store.read(d / "material_context.json"),
                "export": {"last": receipt, "changed": changed},
                "status": status, "undrawn": undrawn(state),
                # 途中で止まった回。残りは「残りの生成を再開」で作る（まとめて作ると、再開した時に同じ場面をまた描く）
                "resumable": status in ("error", "failed", "interrupted", "cancelled") and not (d / "manifest.json").exists()
                             and (d / "manuscript.txt").exists()}

    @bp.route("/api/material-jobs/<job_id>")
    @module.login_required
    def get_library(job_id):
        return jsonify(payload(job(job_id)))

    @bp.route("/api/material-jobs/<job_id>/reviews")
    @module.login_required
    def candidate_reviews(job_id):
        """手直し・追加の候補の自動の見直し。画面が数秒ごとに読むので、素材一覧とは分けて軽く返す。"""
        response = jsonify(material_autoreview.public(job(job_id)))
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @bp.route("/api/material-jobs/<job_id>/sync", methods=["POST"])
    @module.login_required
    def sync(job_id):
        d = job(job_id)
        with store.LOCK:
            # Keep the saved library readable without trying to copy new originals.
            if store.storage_status(d)["level"] == "full":
                return jsonify(payload(d))
            if not (d / "material_context.json").exists():
                manifest = store.read(d / "manifest.json", {}) or {}
                state = store.read(d / "job.json", {}) or {}
                ch = store.channel(manifest.get("channel_id") or state.get("channel_id"))
                defaults = dict(profile(ch["id"]).get("defaults", {}))
                # This is an existing job being imported. Freeze its original quality.
                defaults.pop("openai_quality_by_model", None)
                for key in ("worldview_desc", "style_preset", "provider", "openai_quality", "openai_model", "style_lock"):
                    value = manifest.get(key)
                    if value is None:
                        value = state.get(key)
                    if value is not None:
                        defaults["openai_image_model" if key == "openai_model" else key] = value
                p = store.create_project(module.OUTPUT_ROOT, ch["id"],
                                         manifest.get("title") or state.get("title_override") or job_id, defaults)
                store.bind_job(module.OUTPUT_ROOT, d, p)
            lib, unreadable = store.load_library(d), []
            count = store.sync_originals(d, lib, unreadable)
            if count:
                store.commit_library(d, lib, "sync", {"added": count})
        # 描いている途中の絵は読めないことがある。終わっている回で読めない絵だけを知らせる
        if unreadable and (store.read(d / "job.json", {}) or {}).get("status") in ("running", "queued"):
            unreadable = []
        return jsonify(dict(payload(d), unreadable=unreadable))

    @bp.route("/api/material-jobs/<job_id>/selection", methods=["POST"])
    @module.login_required
    def select(job_id):
        store.selection_change(job(job_id), request.get_json(silent=True) or {})
        return jsonify(payload(job(job_id)))

    @bp.route("/api/material-jobs/<job_id>/edit-note", methods=["POST"])
    @module.login_required
    def edit_note(job_id):
        # Editor directions survive selection changes and undo.
        try:
            store.edit_note_change(job(job_id), request.get_json(silent=True) or {})
        except store.NoteConflict as exc:
            # 両方の文を画面に並べ、どちらを残すかを人が選ぶ
            return jsonify(error=str(exc), code="edit_note_changed", current=exc.current), 409
        return jsonify(payload(job(job_id)))

    def citation_view(d):
        context = store.read(d / "material_context.json", {}) or {}
        return dict(material_citations.public(d), supported=context.get("channel_id") in trello_source_reader.CITATION_CHANNELS)

    @bp.get("/api/material-jobs/<job_id>/citations")
    @module.login_required
    def citations(job_id):
        return private_response(citation_view(job(job_id)))

    @bp.post("/api/material-jobs/<job_id>/citations")
    @module.login_required
    def prepare_citations(job_id):
        """原稿スタジオの出典を読み、書誌をそろえて場面に結び付ける（裏で1〜2分）。画面は GET で待つ。"""
        d = job(job_id)
        context = store.read(d / "material_context.json", {}) or {}
        channel_id, card = context.get("channel_id"), context.get("trello_url", "")
        email = cloudflare_access.verified_email(request.headers)
        if channel_id not in trello_source_reader.CITATION_CHANNELS:
            raise ValueError("このチャンネルの原稿は原稿スタジオにありません。資料の URL から出典を作れます。")
        material_citations.start(d, lambda sentences: trello_source_reader.citations(channel_id, email, card, sentences),
                                 set_job=lambda: module._set_job_card(d.name))
        return private_response(citation_view(d))

    @bp.post("/api/material-jobs/<job_id>/citations/add")
    @module.login_required
    def add_citation(job_id):
        d, body = job(job_id), comment_body()
        module._set_job_card(d.name)
        added = material_citations.add_url(d, body.get("url"), body.get("no"))
        return private_response(dict(citation_view(d), added=added))

    @bp.post("/api/material-jobs/<job_id>/citations/edit")
    @module.login_required
    def edit_citation(job_id):
        d, body = job(job_id), comment_body()
        material_citations.edit(d, body.get("id"), body.get("caption"), body.get("description"))
        return private_response(citation_view(d))

    @bp.post("/api/material-jobs/<job_id>/citations/insert")
    @module.login_required
    def insert_citations(job_id):
        d = job(job_id)
        done, full = material_citations.insert(d, comment_body().get("items"))
        return private_response(dict(payload(d), inserted=done, full=full))

    def comment_actor():
        email = cloudflare_access.verified_email(request.headers)
        if not email and cloudflare_access.required():
            raise ValueError("本人を確認できません。ログインし直してください")
        return email or material_comments.LOCAL

    def comment_body():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError("送信内容を確認してください")
        return body

    def private_response(value):
        response = jsonify(value)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @bp.route("/api/material-jobs/<job_id>/flag-review", methods=["GET", "POST"])
    @module.login_required
    def review_flags(job_id):
        d, actor = job(job_id), comment_actor()
        if request.method == "POST":
            material_flag_review.apply(d, actor, comment_body())
        return private_response(material_flag_review.preview(d, actor))

    @bp.route("/api/me/display-name", methods=["GET", "POST"])
    @module.login_required
    def display_name():
        return private_response(material_comments.display_name(
            module.OUTPUT_ROOT, comment_actor(), comment_body() if request.method == "POST" else None))

    @bp.route("/api/material-jobs/<job_id>/comments", methods=["GET", "POST"])
    @module.login_required
    def comments(job_id):
        d, actor = job(job_id), comment_actor()
        if request.method == "POST":
            return private_response(material_comments.change(d, module.OUTPUT_ROOT, actor, comment_body()))
        return private_response(material_comments.listing(d, actor, request.args.get("since")))

    @bp.route("/api/material-jobs/<job_id>/comments/<comment_id>", methods=["POST"])
    @bp.route("/api/material-jobs/<job_id>/comments/<comment_id>/status", methods=["POST"], defaults={"status": True})
    @module.login_required
    def update_comment(job_id, comment_id, status=False):
        return private_response(material_comments.change(job(job_id), module.OUTPUT_ROOT, comment_actor(),
                                                        comment_body(), comment_id, status=status))

    @bp.route("/materials/asset/<job_id>/<candidate_id>")
    @module.login_required
    def asset(job_id, candidate_id):
        d = job(job_id)
        found = _asset_reference(d, candidate_id)
        if not found:
            raise ValueError("画像が見つかりません")
        filename, digest = found
        path = store.safe_path(d, filename)
        if request.args.get("view") == "card":
            stat = path.stat()
            etag = "card-v1-" + digest
            # Snapshot filenames are content-addressed. Check the validator
            # after authentication and lookup, before decoding or queuing.
            if request.if_none_match.contains_weak(etag):
                response = Response(status=304)
                response.set_etag(etag)
                response.cache_control.max_age = 3600
            else:
                try:
                    data = _card_image(path, stat.st_size, stat.st_mtime_ns, digest)
                except _CardBusy:
                    return Response(status=429, headers={"Retry-After": "1", "Cache-Control": "no-store"})
                response = (send_file(io.BytesIO(data), mimetype="image/webp", conditional=True,
                                      etag=etag, max_age=3600) if data else
                            send_file(path, conditional=True, max_age=3600))
        else:
            response = send_file(path, conditional=True, max_age=3600)
        response.cache_control.public = False
        response.cache_control.private = True
        return response

    @bp.route("/materials/progress-image/<job_id>/<path:filename>")
    @module.login_required
    def progress_image(job_id, filename):
        """進捗画面の一覧に出す小さい絵。原寸は1枚1〜2MBあり、何百枚も並ぶと読み込みが終わらない。

        縮小版はメモリだけに置く（保存先を増やさない）。混んでいる時・縮小できない時は原寸を返す。
        """
        path = store.safe_path(job(job_id) / "images", filename)
        if not path.is_file():
            raise ValueError("画像が見つかりません")
        stat = path.stat()
        try:
            data = _card_image(path, stat.st_size, stat.st_mtime_ns, "progress")
        except _CardBusy:
            data = None
        response = (send_file(io.BytesIO(data), mimetype="image/webp", max_age=0) if data else
                    send_file(path, conditional=True, max_age=0))
        response.cache_control.public = False
        response.cache_control.private = True
        return response

    def draw_images(output, prompts, *, channel_id, defaults, keys, provider, locked, reference=None,
                    source_path=None, **extra):
        from generator import run_parallel_generation
        return run_parallel_generation(
            prompts=prompts, output_dir=output, provider=provider, channel_id=channel_id,
            gemini_api_key=keys["gemini"], openai_api_key=keys["openai"],
            openai_quality=defaults.get("openai_quality", "medium"),
            openai_model=defaults.get("openai_image_model"),
            style_preset=defaults.get("style_preset", "flat_infographic"), concurrency=1,
            reference_image_path=str(reference) if reference and reference.exists() else None,
            edit_image_path=str(source_path) if source_path else None,
            style_lock_text=locked, **extra)

    def character_reference(defaults, config, subject):
        """手直しに渡す人物の見本。先生本人を直す時だけ（ほかの人物・図の手直しには元画像だけ）。"""
        reference = defaults.get("character_ref", "")
        if subject == "professor" and not reference:
            reference = config.get("defaults", {}).get("character_ref", "")
        if subject in ("ordinary", "source"):
            reference = None
        return module.PROJECT_ROOT / reference if reference else None

    def around(d, no):
        """場面の前後の文と、原稿の全部の文。"""
        rows = store.source_rows(d)
        sentences = [str(r.get("sentence") or "") for r in rows]
        at = next((i for i, r in enumerate(rows) if str(r.get("no")) == no), 0)
        return sentences[at - 1] if at else "", sentences[at + 1] if at + 1 < len(sentences) else "", sentences

    def brief_for(d, no, row, picture, instruction, *, ch, locked, route):
        """手直しの依頼を、絵を見て画像AIへの指示に書き直す（edit_brief・カラクリの図とイラスト）。使わない時・作れない時は空。"""
        if not edit_brief.wanted(locked) or route == "realphoto":
            return ""
        others = []
        for other in edit_brief.scenes_named(instruction, no):  # 「場面173の封筒を」。画像AIに見えない絵を、指示を書く AI に見せる
            with store.LOCK:
                lib = store.load_library(d)
            shown = store.visible_candidates(lib, other)
            chosen = next((c for c in shown if c["id"] == lib["selections"].get(other)), shown[-1] if shown else None)
            if chosen:
                others.append((other, store.safe_path(d, chosen["filename"])))
        module._set_job_card(d.name)
        before, after, _ = around(d, no)
        return edit_brief.write(picture, instruction, sentence=str(row.get("sentence") or ""), before=before, after=after,
                                others=others, channel=ch["source_id"], job_id=d.name)

    def plan_now(d, row, route, request, *, defaults, keys, locked):
        """この場面だけ、描く前の設計（scene_plan）を今作る。種類を変えた作り直しと、設計の無い場面の候補に使う（2026-12-30）。

        それまでは、その1文だけを見て「部品3〜5個をつなぐ図」を頼んでいて、要素を詰め込んだ絵に戻っていた。
        作れない時は None（それまでの頼み方で描く）。
        """
        if route not in ("diagram", "illustration") or not scene_plan.enabled(locked):
            return None
        from prompter import FALLBACK_KEY, generate_prompts_batch
        from utils import get_anthropic_client
        module._set_job_card(d.name)
        asked = module._forced_route_user_instructions(route, defaults.get("user_instructions", ""))
        if request.strip():
            asked += f"\nこの場面への編集者の依頼（いちばん優先）：{request.strip()[:800]}"
        title, _own = store.job_titles(store.read(d / "material_context.json", {}) or {})
        try:
            made = (edit_brief.within(PLAN_PATIENCE, lambda: generate_prompts_batch(
                get_anthropic_client(keys.get("anthropic", "")), [{**row, "route": route, "type": route}], title or "センテンス図解",
                asked, worldview_desc=locked, style_lock=True, script=store.source_rows(d))) or [{}])[0]
        except Exception as exc:
            logging.warning("A scene could not be planned: %s", str(getattr(exc, "reason", "") or type(exc).__name__)[:40])
            return None
        return made if made.get("prompt") and not made.get(FALLBACK_KEY) and scene_plan.is_planned(made) else None

    def auto_redraw(d, no, *, ch, config, defaults, keys, row, provider, person, request_id):
        """自動の見直しで外れた候補の描き直し（1枚）。元の候補・採用は変えず「自動で直した案」を足す。"""
        def wanted(candidate):
            with store.LOCK:
                lib = store.load_library(d)
                newest = str(lib["candidates"].get(no, [{}])[-1].get("request_id") or "")
                # 2案を頼んだ時は、もう一方の「自動で直した案」が後ろに付いていてもよい
                return ((d.name, no) not in ACTIVE and candidate["id"] not in lib["hidden_candidates"]
                        and candidate.get("origin") != "board"  # コードで描いた図は、画像AIに描き直させない
                        and (newest == request_id or newest.startswith("auto-"))
                        and store.storage_status(d)["level"] != "full")

        def redraw(base, instruction):
            auto_id, started = "auto-" + secrets.token_hex(12), store.now()
            route = base.get("route") or row.get("route")
            subject = edit_subject(instruction, person) if ch["id"] == "economy" else None
            locked = defaults.get("worldview_desc", "") if defaults.get("style_lock") else ""
            prompt = {"index": 1, "prompt": instruction, "type": route, "section": row.get("chapter_title", ""),
                      "excerpt": row.get("sentence", ""), "keypoint": row.get("sentence", "")[:30],
                      "chapter_index": row.get("chapter_index"), "block_index": row.get("block_index"),
                      "suasi_pose": row.get("suasi_pose", ""), "suasi_pose_reason": row.get("suasi_pose_reason", ""),
                      "style": defaults.get("style_preset", "flat_infographic"), "character": False,
                      "edit_source": True, "edit_mode": "instruction_only", "edit_instruction": instruction,
                      **({"edit_subject": subject} if subject else {}), "allowed_terms": []}
            brief = brief_for(d, no, row, store.safe_path(d, base["filename"]), instruction, ch=ch, locked=locked, route=route)
            if brief:
                prompt["edit_brief"] = brief
            with store.LOCK:
                if (d.name, no) in ACTIVE:
                    return None  # 指示を書いている間に、スタッフが次の操作を始めた
            added = None
            with tempfile.TemporaryDirectory(dir=d, prefix=".variant-", ignore_cleanup_errors=True) as scratch:
                output = Path(scratch) / auto_id
                output.mkdir()
                with IMAGE_SLOTS:
                    result = (draw_images(output, [prompt], channel_id=ch["id"], defaults=defaults, keys=keys,
                                          provider=provider, locked=locked,
                                          reference=character_reference(defaults, config, subject),
                                          source_path=store.safe_path(d, base["filename"])) or [{}])[0]
                done = bool(result.get("success") and result.get("filename"))
                with store.LOCK:
                    lib = store.load_library(d)
                    if done:
                        credit = {k: base[k] for k in ("web_source_url", "attribution", "license") if k in base}
                        added = store.snapshot(d, lib, no, store.safe_path(output, result["filename"]), "自動で直した案",
                                               {**credit, "parent_id": base["id"], "origin": "ai", "route": route,
                                                "provider": provider, "request_id": auto_id,
                                                "presenter": result.get("presenter")})
                    # 終わってから書く（作成中として出すと、その場面の操作を止めてしまう）
                    lib["requests"][auto_id] = {"status": "completed" if done else "failed", "kind": "auto_fix", "no": no,
                                                "requested_images": 1, "created_images": int(done), "started_at": started,
                                                "finished_at": store.now(), "cost_amount": None}
                    lib.setdefault("production_instructions", {})[auto_id] = dict(
                        input="", effective=instruction, preset="", route=route, source=base["id"], person=person,
                        scope="whole", pose="", provider=provider, combine="", regions=[], prompts=[brief or instruction], auto=True)
                    store.commit_library(d, lib, "auto_fix", {"request_id": auto_id})
            return added
        return {"redraw": redraw, "wanted": wanted}

    def review_later(d, no, row, candidates, *, ch, source, instruction, redraw, layout=False):
        """できた候補を裏で見直す。ここで失敗しても、できた候補はそのまま使える。"""
        try:
            before, after, sentences = around(d, no)
            material_autoreview.start(
                d, no, candidates, source=source, instruction=instruction,
                scene={"sentence": str(row.get("sentence") or ""), "before": before, "after": after,
                       "manuscript": "\n".join(sentences), "channel": ch["source_id"], "layout": layout},
                prepare=lambda: module._set_job_card(d.name), **redraw)
        except Exception as exc:
            logging.error("Could not start a variant review: %s", type(exc).__name__)

    @bp.route("/api/material-jobs/<job_id>/variant", methods=["POST"])
    @module.login_required
    def variant(job_id):
        d = job(job_id)
        body = request.form
        request_id = body.get("request_id", "")
        if not store.ID.fullmatch(request_id):
            raise ValueError("操作番号が不正です")
        # A plain upload never starts a paid edit, even with a stray instruction.
        action = body.get("kind")
        new_photo = action == "photo_edit"
        kind = "edit" if new_photo else action
        if kind not in {"generate", "edit", "flip", "upload", "reuse", "text"}:
            raise ValueError("操作が不正です")
        # 画像の文字をその場で打ち替えた結果（2026-12-22・AI なし）。直した範囲だけを元の画像に重ねる
        text_boxes, text_edits = (material_text.parse(body.get("boxes"), body.get("summary")) if kind == "text" else (None, None))
        no = str(body.get("no", ""))
        row = next((r for r in store.source_rows(d) if str(r.get("no")) == no), None)
        context = store.read(d / "material_context.json")
        if not row or not context:
            raise ValueError("素材を読み込んでから操作してください")
        entered = body.get("instruction", "").strip()
        if kind in {"edit", "generate"} and len(entered) > 2000:
            raise ValueError("指示は2,000文字以内で入力してください。")
        extra = entered[:2000]
        count = 2 if body.get("count") == "2" else 1
        # 別の場面の画像をこの場面の候補に入れる（2026-12-09 さゆみさん「16で作った画像を35で使いたい」
        # 「26と28の画像を並べたい」）。画像代はかからない。入れた後は採用・2枚目・手直し・編集への指示が使える。
        source_no = str(body.get("source_no", "")).strip()
        if kind == "reuse":
            if not source_no.isdigit() or source_no == no:
                raise ValueError("使う画像の場面を選んでください")
            if not any(str(r.get("no")) == source_no for r in store.source_rows(d)):
                raise ValueError("指定した場面が見つかりません")
        ch = store.channel(context.get("channel_id") or context.get("source_channel_id"))
        preset = body.get("preset", "")
        target_type = body.get("target_type", "")
        combine_no = body.get("combine_no", "")
        combine_id = body.get("combine_id", "")
        combine_file = request.files.get("combine_image")
        combine = bool(combine_no or combine_id or combine_file is not None)
        if new_photo and (body.get("candidate_id") or preset or count != 1 or body.get("edit_scope", "whole") != "whole"
                          or len(request.files.getlist("image")) != 1):
            raise ValueError("加工する元画像を1枚選んでください。部分修正は取り込んだ候補から使えます。")
        if combine and (kind != "edit" or preset or bool(combine_id) != bool(combine_no)
                        or (combine_id and combine_file is not None) or len(request.files.getlist("combine_image")) > 1):
            raise ValueError("組み合わせる画像を1枚選んでください。")
        if preset or target_type:
            # 文字消し・アイコン追加・種類を変えた作り直しは全チャンネル共通（2026-12-09。それまではロシアだけ）
            if count != 1 or (preset and target_type):
                raise ValueError("この画像操作は、表示中の候補に1枚ずつ使えます")
            if preset:
                if kind != "edit" or preset not in russia_materials.EDIT_PRESETS:
                    raise ValueError("この手直しは選べません")
                extra = russia_materials.EDIT_PRESETS[preset][1]
            web_photo = target_type == "web_photo" and ch["id"] == "russia"
            if target_type and (kind != "generate" or (not web_photo and target_type not in russia_materials.TYPE_LABELS)):
                raise ValueError("作り直す種類を選んでください")
            if target_type and not str(row.get("sentence") or "").strip():
                raise ValueError("この場面に作り直し元の原稿がありません")
        if kind == "edit" and not extra:
            raise ValueError("直したい内容を入力してください")
        scope = body.get("edit_scope", "whole")
        person = body.get("edit_person", "auto")
        if scope not in ("whole", "regions") or person not in ("auto", "ordinary", "professor"):
            raise ValueError("修正範囲と人物の指定を確認してください")
        from channel_styles import is_suasi_style
        defaults = dict(context["profile"], **context.get("generation_settings", {}))
        by_zukai = channel_diagrams.by_engine(defaults)  # 図解スタジオと同じ作り方の回（russia_diagram.py）
        suasi = is_suasi_style(defaults.get("worldview_desc", ""))
        if ((scope == "regions" or "regions" in body) and (kind != "edit" or suasi)
                or person != "auto" and (kind != "edit" or ch["id"] != "economy")):
            raise ValueError("この候補では部分修正・人物指定を使えません")
        from_first = body.get("edit_base") == "first"
        if from_first and (kind != "edit" or scope != "whole" or preset or combine or new_photo):
            raise ValueError("「最初の版から直す」は、画像全体を文章で直す時に使えます")
        if "regions" in body and scope != "regions":
            raise ValueError("囲みを使う場合は「囲んだ部分」を選んでください")
        polygons = material_regions.parse_regions(body.get("regions")) if scope == "regions" else None
        subject = edit_subject(extra, person) if kind == "edit" and ch["id"] == "economy" else None
        config = profile(ch["id"])
        keys = module.resolve_channel_keys(config)
        from suasi_pose import POSE_NAMES
        pose_override = body.get("suasi_pose", "").strip()
        if pose_override and (pose_override not in POSE_NAMES or not suasi):
            raise ValueError("この素材で使える表情・ポーズを選んでください")
        with store.LOCK:
            lib = current_library(d)
            old = lib["requests"].get(request_id)
            if old:
                if old["status"] == "completed":
                    return jsonify(payload(d))
                raise ValueError("この操作は受付済みです。結果を読み込み直してください。自動で再生成しません")
            scene_key = (job_id, no)
            if scene_key in ACTIVE:
                raise ValueError("この場面の候補を作成中です。別の場面は操作できます")
            if store.storage_status(d)["level"] in ("full", "unknown"):
                return jsonify(store.CAPACITY_ERROR), 507
            # Candidates are immutable additions. Other scenes/selection may change
            # while an accepted operation waits for its generation slot.
            if not 0 <= int(body.get("revision", -1)) <= lib["revision"]:
                raise ValueError("別の操作で更新されています。読み込み直してください")
            source, steps = None, []
            # 種類を選んで作る時、候補がまだ1枚も無い場面では元の候補が無くてよい（まとめて作る・2026-12-23）
            if (kind in {"edit", "flip", "text"} and not new_photo) or (target_type and (body.get("candidate_id") or lib["candidates"].get(no))):
                source = store.candidate(lib, no, body.get("candidate_id"))
            elif kind == "reuse":
                source = store.candidate(lib, source_no, body.get("candidate_id"))
            if source and (kind in {"edit", "text"} or target_type) and source["id"] in lib.get("hidden_candidates", {}):
                raise ValueError("候補に戻してから手直ししてください")
            if from_first:
                chain = store.edit_steps(lib, no, source)
                if not chain or not chain[1]:
                    raise ValueError("この候補は、最初の版から直せません。そのまま直してください")
                source, steps = chain[0], [*chain[1], entered]
                extra = "次の直しを、すべて一度に入れてください。\n" + "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
                subject = edit_subject(extra, person) if ch["id"] == "economy" else None
            artwork = store.candidate(lib, combine_no, combine_id) if combine_id else None
            if artwork and combine_id in lib["hidden_candidates"]:
                raise ValueError("組み合わせる画像を候補に戻してください。")
            photo_edit = kind == "edit" and (new_photo or combine or source.get("origin") == "upload"
                                              or bool(source.get("photo_edit")))
            source_type = (source or {}).get("route") or row.get("route")
            variant_offset = sum(c.get("route") == target_type for c in lib["candidates"].get(no, [])) if target_type else 0
            route = target_type or source_type
            if route not in (russia_diagram.LABELS if by_zukai else {"diagram", "illustration", "realphoto"}):
                route = "diagram"
            if route == "realphoto" and not defaults.get("allow_ai_realphoto", True):
                if target_type:
                    raise ValueError("この案件の設定では実写風を生成できません")
                route = "illustration"
            uses_image_ai = (kind in {"generate", "edit"} and target_type not in {"map", "web_photo"}
                             and not (kind == "generate" and route == "map"))
            if uses_image_ai:
                type_providers, _ = module._effective_type_providers(defaults, keys)
                provider = type_providers.get(route) or defaults.get("provider") or "gpt-image"
                if provider not in {"gpt-image", "nanobanana"} or not keys["openai" if provider == "gpt-image" else "gemini"]:
                    raise ValueError("このチャンネルの画像生成設定が未完了です")
            if kind in {"edit", "generate"}:
                # Save before dispatch, including errors and retries, outside the ZIP handoff.
                lib.setdefault("production_instructions", {})[request_id] = dict(
                    input=entered, effective=extra, preset=preset, route=route,
                    source=source["id"] if source else "", person=person, scope=scope, pose=pose_override,
                    provider=provider if uses_image_ai else "", combine=combine_id,
                    regions=polygons if polygons else [],
                    **({"steps": steps, "picked": body.get("candidate_id")} if steps else {}))
            lib["requests"][request_id] = {"status": "running", "kind": action, "no": no,
                                          "operation_id": request.environ.get("studio.operation", ""),
                                          "requested_images": count if uses_image_ai else 0,
                                          **({"preset": preset} if preset else {}),
                                          **({"target_type": target_type} if target_type else {}),
                                          **({"text_edits": text_edits, "source_id": source["id"]} if kind == "text" else {}),
                                          "started_at": store.now(), "cost_amount": None}
            try:
                store.commit_library(d, lib, "operation_started", {"request_id": request_id})
            except OSError as exc:
                if exc.errno not in store.NO_SPACE:
                    raise
                return jsonify(store.CAPACITY_ERROR), 507
            ticket = dict(lib["requests"][request_id])
            registered_revision = lib["revision"]
            ACTIVE[scene_key] = request_id
        if by_zukai and source and target_type in russia_diagram.LABELS and not channel_diagrams.trial(defaults):
            # 「この文はこの種類ではなかった」を、次の回の要所選びの例として残す
            # （絵を見て直した時だけ。描けなかった場面と、試しの回は数えない）
            russia_diagram.remember_type(d.parent, row, store.first_version(lib, no, source).get("route") or row.get("route"),
                                         target_type, job_id)

        def record_prompts(texts):
            """画像AIに実際に渡す指示を、描く前に残す。"""
            with store.LOCK:
                latest = store.load_library(d)
                latest["production_instructions"][request_id]["prompts"] = list(texts)
                store.save(d / "material_library.json", latest)

        def label(region=False):
            """候補の名前。"""
            if preset:
                return russia_materials.EDIT_PRESETS[preset][0]
            if target_type:
                return russia_materials.TYPE_LABELS[target_type] + "の別案" if source else "追加の候補"
            if combine:
                return "組み合わせ案"
            if region:
                return "部分修正案"
            if photo_edit:
                return "写真の加工案"
            return "手直し案" if kind == "edit" else "追加の候補"

        def drawn_by_ai(presenter=None):
            """画像AIの絵に付ける記録。"""
            credit = {}
            if photo_edit:
                credit = material_photo.credits(source, artwork or {})
                credit["photo_edit"] = True
                if artwork:
                    credit["combined_with"] = artwork["id"]
            elif ch["id"] == "russia":
                credit = {k: (source or {}).get(k, "") if kind == "edit" else ""
                          for k in ("web_source_url", "attribution", "license")}
            return {**credit, "parent_id": source["id"] if source else None, "origin": "ai",
                    "route": source_type if kind == "edit" and source_type else route,
                    "provider": provider, "request_id": request_id, "presenter": presenter}

        def by_code(row):
            """いまの絵が、コードで描いた図のままか（人が直した後は、設計と絵が違う）。"""
            return row.get("engine") == "render" and not row.get("hand_fixed")

        def drawn_from_data(**notes):
            """国境のデータで描いた地図に付ける記録。"""
            return {"parent_id": source["id"] if source else None, "route": "map", "origin": "data_map",
                    "request_id": request_id, "attribution": russia_diagram.MAP_CREDIT, "web_source_url": "", **notes}

        def produce(output):
            nonlocal source
            output.mkdir()
            produced, missed = [], []
            if kind == "upload":
                target = material_photo.save_upload(request.files.get("image"), output, "uploaded")
                with open_image(target) as im:
                    im.verify()
                produced.append((target, "取り込んだ候補", {**material_photo.UPLOAD_METADATA, "request_id": request_id}))
            elif kind == "reuse":
                preserved = {k: source[k] for k in ("route", "web_source_url", "attribution", "license", "photo_edit") if k in source}
                produced.append((store.safe_path(d, source["filename"]), f"場面{source_no}の画像",
                                 {**preserved, "parent_id": source["id"], "origin": "reuse",
                                  "reused_from_no": source_no, "request_id": request_id}))
            elif kind == "flip":
                target = output / "flipped.png"
                material_photo.mirror(store.safe_path(d, source["filename"]), target, photo=source.get("route") == "realphoto")
                preserved = {k: source[k] for k in ("route", "web_source_url", "attribution", "license", "photo_edit") if k in source}
                produced.append((target, "左右反転", {**preserved, "parent_id": source["id"], "request_id": request_id}))
            elif kind == "text":
                target = material_text.add(material_photo.candidate_path(d, source), request.files.get("image"), text_boxes, output,
                                           photo=source.get("route") == "realphoto")
                preserved = {k: source[k] for k in ("route", "web_source_url", "attribution", "license", "photo_edit", "presenter") if k in source}
                produced.append((target, "文字を直した案", {**preserved, "parent_id": source["id"], "origin": "text_edit",
                                                     "request_id": request_id}))
            elif target_type == "web_photo":
                path, metadata = material_web_photo.find(row, output, lib["candidates"].get(no, []))
                produced.append((path, "Web写真", {**metadata, "parent_id": source["id"] if source else None, "request_id": request_id}))
            elif by_zukai and (kind == "generate" or not (photo_edit or combine or polygons)):
                # 設計からやり直すか、絵をそのまま直す。どちらも図解スタジオと同じ頼み方
                same = dict(key=keys["openai"], output=output, slot=IMAGE_SLOTS, sent=record_prompts, extra=extra, count=count)
                made, missed = (russia_diagram.touch_up(material_photo.candidate_path(d, source), defaults, preset=preset,
                                                        photo=source_type == "realphoto", **same)
                                if kind == "edit" else russia_diagram.remake(d, row, route, defaults, lib, source=source, **same))
                for path, notes in made:
                    produced.append((path, label(), drawn_by_ai() if uses_image_ai else drawn_from_data(notes=notes)))
            elif target_type == "map":
                target = output / "map.png"
                notes = russia_materials.make_map(row["sentence"], target, no_text=bool(defaults.get("no_image_text")),
                                                  channel="roshia" if ch["id"] == "russia" else ch["id"])
                produced.append((target, "地図", drawn_from_data(map_notes=notes)))
            else:
                source_path = None
                second = None
                if new_photo:
                    original = material_photo.save_upload(request.files.get("image"), output, "original")
                    source_path = original
                elif kind == "edit":
                    source_path = material_photo.candidate_path(d, source)
                if combine:
                    other_path = (material_photo.candidate_path(d, artwork) if artwork else
                                  material_photo.save_upload(combine_file, output, "artwork"))
                    if store.digest(source_path) == store.digest(other_path):
                        raise material_photo.PhotoError("組み合わせる画像には、元画像と違う画像を選んでください。")
                    second = material_photo.edit_copy(other_path, output, "second")
                if photo_edit and not polygons:
                    source_path = material_photo.edit_copy(source_path, output, "first")
                if new_photo:
                    # Save before dispatch so even a failed edit leaves a reusable original. Never auto-adopt.
                    with store.LOCK:
                        latest = store.load_library(d)
                        source = store.snapshot(d, latest, no, original, "取り込んだ元画像", material_photo.UPLOAD_METADATA)
                        if source["id"] in latest["hidden_candidates"]:
                            raise material_photo.PhotoError("同じ元画像が非表示です。候補に戻してから加工してください。")
                        latest["requests"][request_id]["source_id"] = source["id"]
                        latest["production_instructions"][request_id]["source"] = source["id"]
                        store.commit_library(d, latest, "photo_imported", {"request_id": request_id})
                locked = defaults.get("worldview_desc", "") if defaults.get("style_lock") else ""
                if photo_edit:
                    # Do not turn a photo into a channel board or add an unrequested presenter.
                    locked = ""
                # 描く前の設計がある場面は、その設計（要点・部品・書く言葉）で描く。1文だけを見た指示に戻さない（scene_plan）
                # （種類を変えた後の古い設計は使わない。写真・グラフ・画像なしに替えた場面にも使わない）
                planned = (kind == "generate" and not target_type and scene_plan.is_planned(row) and bool(row.get("prompt"))
                           and (row.get("type") or row.get("route")) == route and row.get("route") not in ("web_photo", "chart", "skip"))
                fresh = (plan_now(d, row, route, extra, defaults=defaults, keys=keys, locked=locked)
                         if kind == "generate" and not planned else None)
                # コードで描いた図（board_draw）は、画像AIに描き直させず、設計を書き直してコードで描く。表せない依頼だけ画像AIへ
                board = None
                if board_edit.enabled(locked) and not target_type and not (preset or polygons or photo_edit):
                    shown = source.get("board") if kind == "edit" else scene_plan.board_of(row) if planned and by_code(row) else None
                    if shown:
                        before, after, _ = around(d, no)
                        module._set_job_card(d.name)
                        board = board_edit.revise(shown, extra if kind == "edit" else f"{board_edit.ANOTHER}{extra}", before=before, after=after,
                                                  sentence=row.get("sentence", ""), channel=ch["source_id"], job_id=d.name)
                board = board or scene_plan.board_of(fresh or {})
                if board:
                    board_edit.draw(board, output / "board.png", {**row, "no": no}, locked)
                    produced.append((output / "board.png", label(), {**drawn_by_ai(), "origin": "board", "route": "diagram", "provider": "", "board": board}))
                    if kind == "edit" or count == 1:
                        record_prompts([json.dumps(board, ensure_ascii=False)])
                        return produced, missed
                # 画像全体を文章で直す時は、絵を見て書いた指示も渡す。囲んだ所だけ・写真の加工・決まった操作は、今までどおり
                brief = ("" if kind != "edit" or preset or polygons or photo_edit else
                         brief_for(d, no, row, source_path, extra, ch=ch, locked=locked, route=route))
                prompts = [{"index": i, "prompt": scene_plan.another_version(row["prompt"], extra, i) if planned
                    else scene_plan.with_request(fresh["prompt"], extra) if fresh and i == 1
                    else scene_plan.another_version(fresh["prompt"], extra, i) if fresh
                    else module._build_scene_fix_prompt(
                    row.get("sentence", ""), route, i + variant_offset, extra, defaults,
                    fix_mode="balanced" if target_type else "same_style",
                    style_locked=bool(locked)), "type": route, "section": row.get("chapter_title", ""),
                    # 追加の候補も元の場面と同じ段落の背景色に（2026-11-15。無いと1・2番目の色になっていた）
                    "chapter_index": row.get("chapter_index"), "block_index": row.get("block_index"),
                    "excerpt": row.get("sentence", ""), "keypoint": row.get("sentence", "")[:30],
                    "suasi_pose": pose_override or row.get("suasi_pose", ""),
                    "suasi_pose_reason": "編集画面で選択" if pose_override else row.get("suasi_pose_reason", ""),
                    "suasi_pose_override": bool(pose_override),
                    "diagram_blueprint": (fresh["diagram_blueprint"] if fresh else row.get("diagram_blueprint", {})
                                          if not target_type and (planned or not scene_plan.is_planned(row)) else {}),
                    "style": defaults.get("style_preset", "flat_infographic"), "character": False,
                    "edit_source": kind == "edit",
                    # 手直しは依頼だけを元画像に当て、ほかは変えない（2026-11-19・generator.instruction_edit_prompt）
                    **({"edit_mode": "instruction_only", "edit_instruction": extra} if kind == "edit" else {}),
                    **({"edit_brief": brief} if brief else {}),
                    **({"photo_edit": True} if photo_edit else {}),
                    **({"edit_subject": subject} if subject else {}),
                    "allowed_terms": (fresh["allowed_terms"] if fresh else row.get("allowed_terms") or [] if planned
                                      else module._scene_fix_allowed_terms(row.get("sentence", ""), route))}
                    for i in range(2 if board else 1, count + 1)]
                record_prompts(brief or x["edit_instruction"] if x.get("edit_mode") == "instruction_only" else x["prompt"] for x in prompts)
                reference = (None if combine or (photo_edit and subject != "professor")
                             else character_reference(defaults, config, subject))
                with IMAGE_SLOTS:
                    region = material_regions.prepare(source_path, polygons, provider) if polygons else None
                    composition, with_photo = None, False
                    if second:
                        clean, marked = without_mark(second)
                        composition = (clean, "image/jpeg" if second.suffix == ".jpg" and not marked else "image/png")
                        with_photo = marked or (artwork or {}).get("route") == "realphoto"  # 実写風を足した絵にも印を入れる
                    results = draw_images(
                        # 図解スタジオと同じ作り方の回には、ロシアの背景の決まりと黒い背景の見張りを付けない（夜・地下の絵がある）
                        output, [{**x, "with_photo": True} for x in prompts] if with_photo else prompts,
                        channel_id="" if by_zukai else ch["id"], defaults=defaults, keys=keys, provider=provider,
                        locked=locked, reference=reference, source_path=source_path,
                        **({"composition_reference": composition} if composition else {}),
                        **({"region_edit": region} if region else {}))
                for result in results:
                    if result.get("success") and result.get("filename"):
                        path = store.safe_path(output, result["filename"])
                        if region:
                            material_regions.restore_outside(source_path, path, region, polygons,
                                                             photo=source_type == "realphoto" or with_photo)
                        produced.append((path, label(bool(region)), drawn_by_ai(result.get("presenter"))))
                missed = [r["error"] for r in results if r.get("error")]
                if not produced:
                    if any(r.get("error") == STORAGE_FULL for r in results) or store.storage_status(d)["level"] == "full":
                        raise OSError(errno.ENOSPC, STORAGE_FULL)
                    if any(r.get("error") == russia_materials.BLACK_BACKGROUND_MESSAGE for r in results):
                        raise russia_materials.BlackBackground(russia_materials.BLACK_BACKGROUND_MESSAGE)
                    raw = next((r["error"] for r in results if r.get("error")), "")
                    logging.warning("The image model returned no variant: %s", str(raw)[:160])
                    if new_photo:
                        raise VariantFailed("元画像は取り込みました。加工だけができませんでした。" + image_errors.plain(raw))
                    raise VariantFailed(image_errors.plain(raw))
            return produced, missed

        def still_registered(saved):
            return (ACTIVE.get(scene_key) == request_id and saved["requests"].get(request_id) == ticket
                    and saved["revision"] == registered_revision)

        def save_result(expected_upload=None):
            # Only this request's scratch files are disposable. The snapshot
            # is independent of mutable originals and of legacy operation paths.
            with tempfile.TemporaryDirectory(dir=d, prefix=".variant-", ignore_cleanup_errors=True) as scratch:
                produced, missed = produce(Path(scratch) / request_id)
                if expected_upload and (len(produced) != 1 or store.digest(produced[0][0]) != expected_upload):
                    raise VariantFailed("元の画像と一致しないため保存を中止しました。")
                with store.LOCK:
                    lib = store.load_library(d)
                    if expected_upload and not still_registered(lib):
                        raise VariantFailed("保存中に候補が更新されました。")
                    added = [store.snapshot(d, lib, no, path, label, metadata) for path, label, metadata in produced]
                    if expected_upload and (added[0]["sha256"] != expected_upload
                                            or store.digest(store.safe_path(d, added[0]["filename"])) != expected_upload):
                        raise VariantFailed("元の画像と候補の内容が一致しません。")
                    if by_zukai and route == "map" and kind == "generate" and all(c.get("request_id") != request_id for c in added):
                        raise VariantFailed("前の候補とまったく同じ地図になりました。見せたい地域や地名を「どんな案にするか」に書くと、別の地図になります。")
                    if kind == "text":
                        # 絵は同じで文字だけを直したので、編集への指示・出典の URL もそのまま使う
                        note = lib["edit_notes"].get(source["id"])
                        if note and added[0]["id"] != source["id"]:
                            lib["edit_notes"].setdefault(added[0]["id"], note)
                    # 2案を頼んで1案だけ描けた時は、足りないことと理由を画面に出す
                    short = image_errors.shortfall(produced, missed)["error"]
                    lib["requests"][request_id].update(status="completed", finished_at=store.now(), created_images=len(produced),
                                                       **({"shortfall": short} if short else {}),
                                                       **({"candidate_id": added[0]["id"]} if kind == "text" else {}))
                    store.commit_library(d, lib, "operation_completed", {"request_id": request_id})
                    return added

        try:
            try:
                added = save_result()
            except OSError as full:
                # 取り込み専用。写真加工、AIへの依頼、失われた原本はやり直さない。
                if (full.errno not in store.NO_SPACE or kind != "upload" or uses_image_ai
                        or len(request.files.getlist("image")) != 1):
                    raise
                import studio_operations
                if not studio_operations.can_retry_upload(module):
                    raise
                with store.LOCK:
                    if not still_registered(store.load_library(d)):
                        raise
                stream = request.files["image"].stream
                if not stream.seekable() or stream.seek(0) != 0:
                    raise
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(65536), b""):
                    digest.update(chunk)
                if not stream.tell() or stream.seek(0) != 0:
                    raise
                added = save_result(digest.hexdigest())
        except Exception as exc:
            reason = variant_error(exc)
            with store.LOCK:
                lib = store.load_library(d)
                if kind == "upload" and (ACTIVE.get(scene_key) != request_id
                                         or lib["requests"].get(request_id) != ticket):
                    finished = lib["requests"].get(request_id) or {}
                    if (finished.get("status") == "completed" and finished.get("created_images") == 1
                            and all(finished.get(key) == value for key, value in ticket.items() if key != "status")):
                        return jsonify(payload(d))
                    raise ValueError("受付が変わりました。最新の状態をご確認ください。") from exc
                lib["requests"][request_id].update(status="failed", finished_at=store.now(), error=reason)
                try:
                    store.commit_library(d, lib, "operation_failed", {"request_id": request_id})
                except OSError as failure:
                    if failure.errno not in store.NO_SPACE:
                        raise
                    return jsonify(store.CAPACITY_ERROR), 507
            if isinstance(exc, OSError) and exc.errno in store.NO_SPACE:
                return jsonify(store.CAPACITY_ERROR), 507
            raise ValueError(reason if re.search("元(の)?画像", reason) else reason + KEPT) from exc
        finally:
            with store.LOCK:
                if ACTIVE.get(scene_key) == request_id:
                    ACTIVE.pop(scene_key, None)
        if uses_image_ai and not by_zukai:  # 図解スタジオと同じ作り方の回は、自動の見直しと描き直しをしない
            # 囲んだ部分だけ・写真の加工・組み合わせは、見直しの結果だけ出す（描き直すと指定の外まで変わりうるため）
            simple = not (polygons or photo_edit)
            coded = bool(added) and all(c.get("origin") == "board" for c in added)  # コードで描いた図は、字の中央やふぞろいを見なくてよい
            review_later(d, no, row, added, ch=ch, source=source if kind == "edit" else None, instruction=extra,
                         redraw=auto_redraw(d, no, ch=ch, config=config, defaults=defaults, keys=keys, row=row,
                                            provider=provider, person=person, request_id=request_id) if simple else {},
                         layout=simple and not coded and layout_check.wanted(defaults.get("worldview_desc", "") if defaults.get("style_lock") else "",
                                                               source_type if kind == "edit" and source_type else route))
        return jsonify(payload(d))

    @bp.route("/api/material-jobs/<job_id>/handoff")
    @module.login_required
    def handoff(job_id):
        d = job(job_id)
        with store.LOCK:
            data = store.handoff(d, verify=False)
        store.check_images(d, data)  # 絵を読むのは鍵の外（ほかの人の採用を待たせない）
        if table := data.get("table"):  # どの番号を入れてあるかは、窓に理由も出す
            if table["chosen"]:
                table["why"] = "前に書き出した時の番号を入れてあります。"
            else:
                table["suggested"], table["why"] = store.suggested_table_start(
                    module.OUTPUT_ROOT, d, data["context"].get("project_id", ""))
        return jsonify(data)

    @bp.route("/materials/jobs/<job_id>/download")
    @module.login_required
    def download(job_id):
        return build_download(job_id)

    @bp.route("/api/material-jobs/<job_id>/export", methods=["POST"])
    @module.login_required
    def export(job_id):
        body = request.get_json(silent=True) or {}
        return build_download(job_id, record=True, expected_revision=body.get("revision"),
                              expected_hash=body.get("selection_hash"), table_start=body.get("table_start"))

    @bp.route("/api/material-jobs/<job_id>/review.csv")
    @module.login_required
    def review_csv(job_id):
        _, content = material_review.review_csv(job(job_id), request.args.get("comments", "all"))
        response = send_file(io.BytesIO(content), mimetype="text/csv; charset=utf-8",
                             as_attachment=True, download_name=f"review_{job_id}.csv")
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/api/material-jobs/<job_id>/review.xlsx", methods=["POST"])
    @module.login_required
    def review_workbook(job_id):
        # Only the small previews are retained. Original files/selection are read-only.
        stream, title, count, retried = material_restage.workbook(
            module, job(job_id), request.args.get("comments", "all"))
        try:
            if retried:
                response_size = stream.seek(0, 2)
            stream.seek(0)
            response = send_file(stream, mimetype=material_review.XLSX_MIME,
                                 as_attachment=True, download_name=f"review_{job_id}.xlsx")
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Review-Title"] = quote(title, safe="")
            response.headers["X-Review-Rows"] = str(count)
            response.call_on_close(stream.close)
            if retried:
                response.content_length = response_size
                io_rescue.count("recovered")
            return response
        except Exception:
            stream.close()
            raise

    def build_download(job_id, record=False, expected_revision=None, expected_hash=None, table_start=None):
        """採用素材の ZIP。鍵（全部の回で1つ）を持つのは、内容を決める時と記録する時だけ。

        絵を読んで ZIP に書く間も持っていたので、誰かが書き出すと、ほかの人の採用・メモまで返ってこなかった（2026-12-23）。
        採用した絵は中身の印が名前の、書き換わらないファイルなので、鍵の外で読んでよい（書きながら印を照合する）。
        """
        from material_vault import capture_export
        d = job(job_id)
        with store.LOCK:
            data = store.handoff(d, verify=False)
            if record and (expected_revision != data["material_revision"] or expected_hash != data["selection_hash"]):
                raise ValueError("書き出す内容が更新されました。もう一度内容を確認してください")
            if table_start is not None and data.get("table") and store.set_table_start(d, table_start):
                data = store.handoff(d, verify=False)
            memos = flag_memos(d)
        target, data, recheck = material_restage.archive(module, d, data, record, memos, write_export, flag_memos)
        try:
            with store.LOCK:
                if recheck:
                    recheck()  # final comparison inside the commit lock
                if record:
                    store.save(d / "material_last_export.json", {"revision": data["material_revision"],
                               "selection_hash": data["selection_hash"], "exported_at": data["exported_at"]})
                # 書いている間に別の採用が入ったら、倉庫への控えは次の書き出しで取る（控えは記録と絵がそろった時だけ）
                if store.load_library(d)["revision"] == data["material_revision"]:
                    capture_export(d, data, target, record)
        except BaseException:
            if recheck:
                target.close()
            else:
                target.unlink(missing_ok=True)
            raise
        name = data["table"]["archive_name"] if data.get("table") else "materials_" + job_id + ".zip"
        response = module._send_temp_zip(target if recheck else str(target), name)
        if recheck:
            io_rescue.count("recovered")
        return response

    module.app.register_blueprint(bp)


def flag_memos(d):
    """場面ごとの「要修正」のメモ（書き出しの一覧に載せる）。"""
    memo = material_review.HEADERS.index("要修正メモ")
    return {str(r["values"][0]): r["values"][memo] for r in material_review.review_rows(d, comments="none")[1]}


def _add_image(archive, path, name, sha256, no):
    """絵を ZIP に入れながら、採用した時と同じ中身かを確かめる（読むのは1回だけ）。"""
    info = zipfile.ZipInfo.from_file(path, name)
    checksum = hashlib.sha256()
    with open(path, "rb") as source, archive.open(info, "w") as target:
        while part := source.read(1024 * 1024):
            checksum.update(part)
            target.write(part)
    if checksum.hexdigest() != sha256:
        raise ValueError(store.CHANGED_IMAGE.format(no=no))


def write_export(d, data, target, record, memos=None):
    review_notes = flag_memos(d) if memos is None else memos
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as archive:
        stream = io.StringIO()
        writer = csv.writer(stream)
        table = data.get("table")  # 図解スタジオと同じ作り方の回：番号・章・種類を、ディレクターの表に合わせて書く
        writer.writerow(["章", "番号", "原稿", "表示", "採用画像", "編集への指示", "出典", "クレジット", "版", "要修正メモ", "コメント",
                         *(["種類"] if table else [])])
        written = set()
        for row in data["rows"]:
            for item in store.row_images(row):
                asset = item["asset"] or {}
                name = asset.get("archive_filename") or asset.get("filename", "")
                if name and name not in written:
                    _add_image(archive, store.safe_path(d, asset["filename"]), name, asset["sha256"], row["no"])
                    written.add(name)
                if asset:
                    asset["filename"] = name  # References in the ZIP resolve inside this ZIP.
                writer.writerow([material_review.csv_text(v) for v in [
                    row["chapter_title"] if table else row["chapter_index"],
                    item.get("table_number") or row["table_number"] if table else item["number"],
                    row["sentence"], material_review.DISPLAY.get(row["display"], row["display"]) if table else row["display"], name,
                    item["edit_note"], asset.get("web_source_url", ""), asset.get("attribution", ""),
                    asset.get("sha256", ""), review_notes.get(str(item["number"]), ""), "",
                    *([material_review.ROUTES.get(asset.get("route"), "")] if table else [])]])
        archive.writestr("採用素材.csv", "\ufeff" + stream.getvalue())
        archive.writestr("material-handoff.json", json.dumps(data, ensure_ascii=False, indent=2))
        archive.writestr("README.txt", ("" if not table else "採用した画像 {images} 枚（番号 {start}〜{last}）。採用の無い場面は番号を空け、"
                                        "同じ場面の2枚以上は a・b で区別します。\n".format(**table)) +
                         "採用した素材と原稿の対応です。推定時刻は音声に未同期です。\n"
                         "ready_for_editing は素材の準備状態で、動画の最終承認ではありません。\n" +
                         ("" if record else "この旧ダウンロード経路は、素材画面の書き出し記録・変更照合の対象外です。\n"))
