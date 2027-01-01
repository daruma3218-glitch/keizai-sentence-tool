#!/usr/bin/env python3
"""素材スタジオ（旧センテンスつくーる） - Flask Web アプリ

原稿をセンテンス単位に分割して、各文に対応する図解を一括生成する。
出力: テーブル表示（Web）+ CSV ダウンロード（Excel / Sheets 用）
"""

import functools
import io
import csv
import json
import logging
import os
import re
import secrets
import sys
import shutil
import threading
import zipfile
from collections import Counter, OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from flask import (
    Response,
    Flask,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)

from utils import decode_text, load_env, load_json, SNAPSHOT_IO_LOCK
from safe_paths import job_directory, contained_path
from safe_images import open_image
from PIL import __version__ as PILLOW_VERSION
import channel_access
import cloudflare_access
import material_tutorial
import memory_watch
import image_errors
import material_store
import material_views
import io_rescue
import edit_brief
import scene_plan
import channel_diagrams
from russia_materials import BLACK_BACKGROUND_MESSAGE
from channel_styles import is_suasi_style
from character_refs import edit_subject
import zukai_style
from pipeline import SentencePipeline, VALID_STYLES
from generator import (PROVIDER_NANOBANANA, PROVIDER_GPT_IMAGE, STAND_IN_PHOTO_RULE, VALID_PROVIDERS,
                       OPENAI_IMAGE_MODEL_CHOICES, resolve_openai_image_model,
                       gemini_options, gemini_options_label)


PROJECT_ROOT = Path(__file__).parent


def _resolve_output_root() -> tuple[Path, str, bool]:
    """ジョブ出力の保存ルートを決める。

    Render ではアプリ直下のファイルは再デプロイ/再起動で消えるため、
    永続ディスク（通常 /data）を優先する。DATA_DIR を設定し忘れても
    /data がマウントされていれば自動で使う。
    """
    data_dir = os.environ.get("DATA_DIR", "").strip()
    if data_dir:
        root = Path(data_dir)
        return root, "DATA_DIR", root.exists()
    render_disk = Path("/data")
    if render_disk.exists() and os.access(str(render_disk), os.W_OK):
        return render_disk, "auto:/data", True
    return PROJECT_ROOT, "project", False


OUTPUT_ROOT, OUTPUT_STORAGE_MODE, OUTPUT_IS_PERSISTENT = _resolve_output_root()
OUTPUT_DIR = OUTPUT_ROOT / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

load_env(PROJECT_ROOT)


def load_channels() -> list:
    """channels.json を読み込みチャンネル一覧を返す（無ければ default 1件）。"""
    data = load_json(PROJECT_ROOT / "channels.json", {})
    chans = data.get("channels", []) if isinstance(data, dict) else []
    if not chans:
        chans = [{"id": "default", "name": "共通（デフォルト）", "api_env_prefix": "", "defaults": {}}]
    if isinstance(data, dict) and data.get("openai_quality_by_model"):
        for channel in chans:
            channel.setdefault("defaults", {})["openai_quality_by_model"] = data["openai_quality_by_model"]
    return chans


def _initial_openai_quality(model: str, defaults: dict, requested: str | None = None) -> str:
    """New jobs use the selected model's default. Older project profiles keep their saved quality."""
    quality = requested or defaults.get("openai_quality_by_model", {}).get(model) or defaults.get("openai_quality")
    return quality if quality in ("low", "medium", "high") else "medium"


def get_channel(channel_id: str) -> dict:
    for c in load_channels():
        if c.get("id") == channel_id:
            return c
    return load_channels()[0]


def resolve_channel_keys(channel: dict) -> dict:
    """チャンネルの api_env_prefix から各APIキーを解決（無ければ共通キーにフォールバック）。"""
    prefix = (channel.get("api_env_prefix") or "").strip()
    def pick(name):
        if prefix:
            v = os.environ.get(f"{prefix}_{name}", "").strip()
            if v:
                return v
        return "" if channel.get("dedicated_keys_only") else os.environ.get(name, "").strip()
    return {
        "anthropic": pick("ANTHROPIC_API_KEY"),
        "gemini": pick("GEMINI_API_KEY"),
        "openai": pick("OPENAI_API_KEY"),
    }


def _effective_type_providers(defaults: dict, ch_keys: dict):
    """タイプ別プロバイダのうち、キー未設定のものを外して主プロバイダ代替にする。

    例: 図解=gpt-image 設定でも OPENAI キーが無いチャンネルでは、その指定だけ外して
    主プロバイダ（nanobanana等）で生成する。ジョブをエラーで止めない。
    戻り値: (有効な type_providers, 代替が発生した説明メモのリスト)
    """
    tp = dict((defaults or {}).get("type_providers") or {})
    notes = []
    for t, p in list(tp.items()):
        if p == PROVIDER_GPT_IMAGE and not (ch_keys or {}).get("openai"):
            notes.append(f"{t}: gpt-image 指定だが OPENAI キー未設定 → 主プロバイダで代替")
            tp.pop(t)
        elif p == PROVIDER_NANOBANANA and not (ch_keys or {}).get("gemini"):
            notes.append(f"{t}: nanobanana 指定だが GEMINI キー未設定 → 主プロバイダで代替")
            tp.pop(t)
    return tp, notes


def _resolve_secret_key() -> str:
    """安定した SECRET_KEY を取得する。

    優先順: 環境変数 SECRET_KEY → 永続ファイル(.secret_key) → 新規生成して永続化。
    こうすることでサーバー再起動やワーカー間でも同じ鍵を使い、
    セッション（ログイン状態）が無効化されない。
    """
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    key_file = (OUTPUT_ROOT if OUTPUT_IS_PERSISTENT else PROJECT_ROOT) / ".secret_key"
    try:
        if key_file.exists():
            saved = key_file.read_text(encoding="utf-8").strip()
            if saved:
                return saved
        new_key = secrets.token_hex(32)
        key_file.write_text(new_key, encoding="utf-8")
        return new_key
    except Exception:
        # ファイルに書けない環境では一応ランダム（最終手段）
        return secrets.token_hex(32)


app = Flask(__name__)
memory_watch.attach(app)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20MB
app.secret_key = _resolve_secret_key()
# セッションを永続化（ブラウザを閉じても・長時間ダウンロード中でも切れない）
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=14)

# 固定の入口用スクリプトだけを既存の static と同じ認証で / から配信する。
app.add_url_rule("/studio-entry-recovery.js", endpoint="static", defaults={"filename": "studio-entry-recovery.js"})

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")

# ジョブ状態（メモリ）
_jobs: dict = {}
_job_logs: dict = {}
_jobs_lock = threading.Lock()
# route_feedback.jsonl への追記を直列化（同時フィードバックでも行が壊れないように）
FEEDBACK_LOCK = threading.Lock()


def _safe_job_dir(job_id: str):
    """OUTPUT_DIR 直下のジョブディレクトリだけを返す。"""
    return job_directory(OUTPUT_DIR, job_id)


def _safe_download_name(text: str, fallback: str = "download") -> str:
    return "".join(c for c in (text or "") if c not in r'\/:*?"<>|').strip()[:50] or fallback


# ====== 認証 ======
@app.before_request
def accept_cloudflare_access():
    """旧入口を閉じ、素材の画面・APIより前にCloudflareの証明を毎回検証する。"""
    return cloudflare_access.enforce_studio_access(
        "https://sozai.apprendre.jp", health_paths=("/version", "/google-privacy", *material_tutorial.FILES))


@app.before_request
def keep_to_own_channels():
    """受け持ちのチャンネルだけに絞られた人を、ほかのチャンネルの画面・絵・操作に入れない（2026-12-26）。"""
    return channel_access.guard(sys.modules[__name__])


app.jinja_env.globals["own_channels"] = channel_access.own


@app.before_request
def validate_job_path():
    job_id = (request.view_args or {}).get("job_id")
    if job_id is not None and _safe_job_dir(job_id) is None:
        return jsonify({"error": "ジョブが見つかりません"}), 404


def login_required(f):
    @functools.wraps(f)
    def decorated(*args, **kwargs):
        if not APP_PASSWORD:
            return f(*args, **kwargs)
        if not session.get("authenticated"):
            # fetch() で呼ばれる API 系にログインページ(HTML)を返すと、フロントが
            # 「Unexpected token '<' ... is not valid JSON」という意味不明なエラーになる。
            # JSON で 401 を返し、UI に「ログインし直して」と表示させる。
            if request.path.startswith("/api/") or request.path == "/start":
                # 読み直しは勧めない（開始の画面に入れた原稿が消える）
                return jsonify({"error": "ログインが切れています。別のタブで素材スタジオを開いてログインし、この画面に戻って、もう一度押してください。"}), 401
            session["login_next"] = request.full_path.rstrip("?") if request.path.startswith(("/materials", "/progress/")) else "/"
            return redirect(url_for("login"))
        if "job_id" in kwargs:
            from material_vault import before_job
            if not before_job(kwargs["job_id"]):
                return jsonify({"error": "保管済みの候補を復元できません。空き容量と保管先を確認してから、もう一度開いてください。"}), 503
        return f(*args, **kwargs)
    return decorated


import production_history
production_history.install(app, login_required, lambda: OUTPUT_DIR, diagram=False,
                           visible=lambda job_id: channel_access.may_job(sys.modules[__name__], job_id))


@app.route("/settings/api-usage")
@app.route("/api/key-attribution")
@login_required
def key_attribution():
    """ログイン後の課金先診断。キー本体は返さず、末尾と参照元だけを返す。"""
    if not APP_PASSWORD:
        return jsonify({"error": "診断にはアプリのログイン設定が必要です。"}), 403
    channels = load_channels()
    resolved = {c["id"]: resolve_channel_keys(c)["gemini"] for c in channels}
    rows = []
    for channel in channels:
        channel_id = channel["id"]
        prefix = (channel.get("api_env_prefix") or "").strip()
        dedicated_env = f"{prefix}_GEMINI_API_KEY" if prefix else "GEMINI_API_KEY"
        has_dedicated = bool(os.environ.get(dedicated_env, "").strip())
        key = resolved[channel_id]
        rows.append({
            "channel_id": channel_id,
            "channel_name": channel.get("name", channel_id),
            "configured": bool(key),
            "key_suffix": key[-4:] if len(key) > 4 else "",
            "source_env": dedicated_env if has_dedicated else ("GEMINI_API_KEY" if key else None),
            "common_fallback": bool(prefix and key and not has_dedicated),
            "shared_with_channels": [other for other, value in resolved.items()
                                     if other != channel_id and key and value == key],
        })
    data = {"service": "keizai-sentence-tool", "provider": "gemini", "channels": rows}
    if request.path == "/settings/api-usage":
        response = make_response(render_template("api_usage.html", audit=data))
    else:
        response = jsonify(data)
    response.headers["Cache-Control"] = "no-store"
    return response


material_tutorial.register(app)


@app.route("/google-privacy")
def google_privacy():
    """Public, static disclosure only; no account, job, image or session data."""
    return render_template("google_privacy.html")


@app.route("/version")
def version():
    """Render が実際にどの版を読んでいるか確認するための軽量診断。"""
    # Render polls this same URL every few seconds. Keep the probe on the
    # serving worker and check its storage, without waiting on a remote relay.
    # The user agent selects a smaller public response, never access rights.
    if request.user_agent.string.startswith("Render/"):
        ready = OUTPUT_DIR.is_dir()
        return jsonify(ready=ready, git_commit=os.environ.get("RENDER_GIT_COMMIT", "")), 200 if ready else 503, {
            "Cache-Control": "no-store", "Vary": "User-Agent"}
    import subscription_runtime
    from image_memory import generation_status
    from router import CLAUDE_MODEL as routing_model, EXTRACT_MODEL
    from prompter import CLAUDE_MODEL as design_model
    from verifier import CLAUDE_MODEL as review_model
    upload_html = ""
    try:
        upload_html = (PROJECT_ROOT / "templates" / "upload.html").read_text(encoding="utf-8")
    except Exception:
        upload_html = ""
    # サブスクLLMゲートウェイの状態 (2026-08-10)。真偽値のみ・秘密は返さない。
    try:
        from subsk_gateway import _conf, _worker_alive
        subsk_enabled = _conf() is not None
        subsk_worker = _worker_alive() if subsk_enabled else False
    except Exception:
        subsk_enabled = False
        subsk_worker = False
    default_model = resolve_openai_image_model()
    guard = globals().get("_deploy_guard")
    return jsonify({
        "production_history": {"policy": production_history.PURPOSE, "published_days": 30,
                               "include_adopted": True, "keep_instructions": True},
        "service": "keizai-sentence-tool",
        "material_views": material_views.status(),
        "io_rescue_v1": io_rescue.status(),
        "material_flag_review": {"select": True, "history": True, "restore": True},
        "openai_image_models": [m for m, _ in OPENAI_IMAGE_MODEL_CHOICES],
        "default_openai_image_model": default_model,
        "russia_realphoto_frame": "16:9",
        "default_openai_quality": _initial_openai_quality(default_model, get_channel("default")["defaults"]),
        "material_studio": {"version": material_store.VERSION, "entry": "/materials",
                            "immutable_candidates": True, "handoff_schema": 1,
                            "background_candidates": True, "selection_revision": True,
                            "edit_notes": True, "scene_edit_notes": True,
                            "russia_image_actions": True, "russia_ordered_images": True,
                            "ordered_images_all_channels": True, "photo_edit": True, "combine_images": True,
                            "russia_diagrams_here": channel_diagrams.switched(sys.modules[__name__]),
                            "intake_open": guard.intake_open() if guard else None},
        "image_generation": {**generation_status(), "operation_slots": studio_operations.limit(),
                             "accepted_operations_limit": studio_operations.queue_limit()},
        "git_commit": os.environ.get("RENDER_GIT_COMMIT", ""),
        "pillow_version": PILLOW_VERSION,
        "file_boundary_version": 1,
        "service_name": os.environ.get("RENDER_SERVICE_NAME", ""),
        "template_has_style_preset_input": 'name="style_preset"' in upload_html,
        "template_has_diagram_style_text": "図解スタイル" in upload_html,
        "output_dir": str(OUTPUT_DIR),
        "output_storage_mode": OUTPUT_STORAGE_MODE,
        # 画像の保存先の空き。数字だけ（いっぱいになって止まる前に気づくため）
        "image_storage": material_store.storage_space(OUTPUT_ROOT),
        # 受け持ちのチャンネルだけに絞っている人の数（読めない時は None）。だれかは返さない（2026-12-26）
        "channel_limited_people": channel_access.count(OUTPUT_ROOT),
        # 完了の知らせ（Chatwork）を送れる状態か。真偽値だけ・鍵の値は返さない（2026-11-20）
        "job_notice_ready": bool(_notice_token()),
        "output_is_persistent": OUTPUT_IS_PERSISTENT,
        "data_dir_env": os.environ.get("DATA_DIR", ""),
        "subsk_gateway_enabled": subsk_enabled,
        "subsk_worker_alive": subsk_worker,
        "routing_version": subscription_runtime.ROUTING_VERSION,
        "editorial_models": {"selection": routing_model, "data_extraction": EXTRACT_MODEL,
                             "design": design_model, "image_review": review_model},
        "llm_billing": "subscription_cli_only", "llm_api_fallback": False,
        # 従量APIへの明示の切り替え（既定オフ・2026-09-28）。ツール名・環境変数の名前・真偽値だけ
        "llm_api_switch": subscription_runtime.api_switch_status(),
        "checked_at": datetime.now().isoformat(),
    }), 200, {"Cache-Control": "no-store", "Vary": "User-Agent"}


@app.route("/login", methods=["GET", "POST"])
def login():
    studio_home = url_for("materials.home")
    if not APP_PASSWORD or session.get("authenticated"):
        return redirect(studio_home)
    error = None
    if request.method == "POST":
        if request.form.get("password", "") == APP_PASSWORD:
            session.permanent = True  # 14日間有効（PERMANENT_SESSION_LIFETIME）
            session["authenticated"] = True
            destination = session.pop("login_next", studio_home)
            return redirect(destination if destination.startswith("/") and not destination.startswith("//") and "\\" not in destination else studio_home)
        error = "パスワードが正しくありません"
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("materials.home"))


# ====== ジョブ管理 ======
def _set_job_state(job_id: str, **kwargs):
    with _jobs_lock:
        if not (OUTPUT_DIR / job_id).is_dir():
            _jobs.pop(job_id, None)  # 消した回の記録を作り直さない（中身の無い回が「作業中」に見え、更新が始まらなくなる）
            return
        if job_id not in _jobs:
            try:
                saved = material_store.read(OUTPUT_DIR / job_id / "job.json", {})
                if isinstance(saved, dict):
                    _jobs[job_id] = saved
            except (OSError, ValueError):
                pass
        state = _jobs.setdefault(job_id, {})
        state.update(kwargs)
        if kwargs.get("status") in {"running", "queued"}:
            from job_recovery import runtime_owner
            state["runtime_owner"] = runtime_owner()
        state["updated_at"] = datetime.now().isoformat()
        try:
            material_store.save(OUTPUT_DIR / job_id / "job.json", state)
        except Exception as exc:
            logging.warning("Could not save a studio job state: %s", type(exc).__name__)


def _get_job_state(job_id: str) -> dict:
    with _jobs_lock:
        if job_id in _jobs:
            return dict(_jobs[job_id])
    job_path = OUTPUT_DIR / job_id / "job.json"
    if job_path.exists():
        try:
            state = material_store.read(job_path, {})
            return state if isinstance(state, dict) else {}
        except Exception:
            pass
    return {}


def _add_log(job_id: str, category: str, message: str, detail: str = ""):
    entry = {
        "time": datetime.now().strftime("%H:%M:%S"),
        "category": category,
        "message": message,
        "detail": detail,
    }
    path = OUTPUT_DIR / job_id / "logs.json"
    if not path.parent.is_dir():
        return
    with _jobs_lock:
        try:
            if job_id not in _job_logs:
                previous = material_store.read(path, [])
                if not isinstance(previous, list):
                    raise ValueError("invalid log history")
                _job_logs[job_id] = previous
            _job_logs[job_id].append(entry)
            material_store.save(path, _job_logs[job_id], indent=None)
        except (OSError, ValueError) as exc:
            logging.warning("Could not append studio job log: %s", type(exc).__name__)



# ====== 順番待ち（生成は一度に1回だけ） ======
# 2026-09-28 社長「誰かが作業している時にシステムで分かるようにできないのかな？おわったことが
# わかるようになっていればいいよね」。本番は1台（512MB）で全チャンネル共通、指示文づくり・検品の
# AI も社長の PC 1台を共有する。9/27 は2つの回が同時に動いてメモリ不足で落ち、指示文が時間切れで
# 簡易版になった。生成は一度に1回だけにし、2件目以降は順番待ち→前の回が終わると自動で始める。
# 1枚の作り直し（🔄）やシーン直しは軽いので対象外（待たずにできる）。
_GENERATION_SLOT = threading.Lock()
_QUEUE_LOCK = threading.Lock()
_QUEUE: list = []            # 順番待ちの job_id（先頭が次）
_RUNNING = {"job_id": None}  # いま作っている job_id
_RESUME_LOCK = threading.Lock()
_REDRAWING = Counter()       # 1枚だけ直している回 → 直している枚数（_RESUME_LOCK で守る）
_REDRAWING_SCENES = set()    # いま直している場面（回, 番号）。二人が同じ場面を同時に頼んでも、2枚分は描かない


def _being_redrawn(job_id: str) -> bool:
    with _RESUME_LOCK:
        return _REDRAWING[job_id] > 0


def _one_picture(view):
    """1枚の直し。生成中・順番待ちの回は断り、直している間はその回の再開を始めさせない（2026-12-23）。

    生成の本体は、始めた時の記録（rows_progress.json）を手元に持って書き続ける。重なると同じ場面を2度描き、
    指示を入れて直した絵と記録が、後から上書きされて消えることがあった。
    """
    @functools.wraps(view)
    def guarded(job_id, no):
        scene = (job_id, no)
        with _RESUME_LOCK:
            if _job_busy(job_id):
                return _busy_reply()
            if scene in _REDRAWING_SCENES:
                return jsonify(error="この場面は、いま作り直しています。1〜2分後に、できた絵を確かめてください。"), 409
            _REDRAWING_SCENES.add(scene)
            _REDRAWING[job_id] += 1
        try:
            return view(job_id, no)
        finally:
            with _RESUME_LOCK:
                _REDRAWING_SCENES.discard(scene)
                _REDRAWING[job_id] -= 1
                if _REDRAWING[job_id] <= 0:
                    del _REDRAWING[job_id]
    return guarded


def generation_board() -> dict:
    """いま作っている回と順番待ちの回（画面上部の表示用）。"""
    with _QUEUE_LOCK:
        running, waiting = _RUNNING["job_id"], list(_QUEUE)

    def brief(job_id):
        st = _get_job_state(job_id) if job_id else {}
        channel = get_channel(st.get("channel_id", "")) if st else {}
        trial = channel_diagrams.trial(st)  # 試しの回の題と名前は、ほかの人の画面にも知らせにも出さない
        if st and not channel_access.may(st.get("channel_id", "")):
            # 順番が分かるように、件数と進み具合だけを見せる
            return {"id": job_id, "title": channel_access.OTHER, "locked": True, "trial": True, "creator": "", "channel": "", "message": "",
                    "percent": st.get("percent", 0), "started": _job_started_jst(job_id), "status": st.get("status", "unknown")}
        return {"id": job_id, "title": "試しの回" if trial else _shown_title(st, "（題を分析中）"), "trial": trial,
                "creator": "" if trial else st.get("creator", ""), "channel": channel.get("name", ""),
                "percent": st.get("percent", 0), "started": _job_started_jst(job_id),
                "status": st.get("status", "unknown"), "message": channel_access.plain(st.get("message", ""))}
    return {"running": brief(running) if running else None, "waiting": [brief(j) for j in waiting]}


def _job_started_jst(job_id: str) -> str:
    """job_id（サーバーの時刻。本番は UTC）から日本時間の「時:分」。9/28 試験で 09:02 が 00:02 と出た。"""
    try:
        started = datetime.strptime(str(job_id)[:15], "%Y%m%d_%H%M%S").astimezone()  # サーバーの時刻として解釈
    except ValueError:
        return ""
    from zoneinfo import ZoneInfo
    return started.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%H:%M")


def _queue_message(job_id: str) -> str:
    board = generation_board()
    waiting_ids = [w["id"] for w in board["waiting"]]
    position = waiting_ids.index(job_id) if job_id in waiting_ids else 0
    running = board["running"]
    who = f"（{running['creator']}さん）" if running and running.get("creator") else ""
    now = f"いま「{running['title']}」{who}を作成中。" if running else ""
    return f"順番待ち: {now}前に {position + (1 if running else 0)} 件。終わりしだい自動で始まります"


def _back_to_finished(job_id: str, why: str) -> bool:
    """完成した回の、描けなかった絵だけを描く途中で止まった時に、完成した回へ戻す。戻したら True。

    why は、残りの絵を描けなかったわけ。状態の文に添える。
    """
    try:
        import russia_diagram
        from job_recovery import completed_state
        manifest = russia_diagram.back_to_finished(OUTPUT_DIR / job_id)
        if manifest is None:
            return False
        done, left = completed_state(manifest), manifest.get("ai_missing")
    except Exception as exc:
        logging.warning("Could not restore a finished job: %s", type(exc).__name__)
        return False
    if left:  # ボタンの名前は、完成した回では変わる
        done["message"] += "。" + why.replace("残りの生成を再開", f"描けなかった {left} 枚だけを描く")
    _set_job_state(job_id, **done)
    return True


def _run_pipeline_thread(job_id: str, *args, **kwargs):
    """順番待ちを入れて、生成の本体（_run_pipeline_body）を一度に1回だけ動かす。"""
    slot = _GENERATION_SLOT
    with _QUEUE_LOCK:
        _QUEUE.append(job_id)
    last_message = ""
    import job_control
    try:
        while True:
            if job_control.requested(OUTPUT_DIR / job_id):
                # 順番待ちのまま止めた：列から外して終える（何も作っていない）
                with _QUEUE_LOCK:
                    if job_id in _QUEUE:
                        _QUEUE.remove(job_id)
                job_control.clear(OUTPUT_DIR / job_id)
                if not _back_to_finished(job_id, "残りの絵は、描き始める前に止めました。"):
                    _set_job_state(job_id, status="cancelled", message="順番待ちのまま止めました。続きは「残りの生成を再開」から。", percent=0)
                _add_log(job_id, "system", "利用者の操作で順番待ちを取り消しました")
                return
            with _QUEUE_LOCK:
                first = bool(_QUEUE) and _QUEUE[0] == job_id
            # 空いていればすぐ始める。待つときは先に「順番待ち」を画面に出してから待つ
            if first and slot.acquire(timeout=3 if last_message else 0.05):
                break
            message = _queue_message(job_id)
            if message != last_message:
                _set_job_state(job_id, status="queued", message=message, percent=0)
                last_message = message
            if not first:
                import time as _time
                _time.sleep(3)
    except Exception:
        with _QUEUE_LOCK:
            if job_id in _QUEUE:
                _QUEUE.remove(job_id)
        # 「順番待ち」のまま残すと、二度と始まらないのに再開もできない（2026-12-23）
        if not _back_to_finished(job_id, "残りの絵は、順番待ちの途中で止まりました。"):
            _set_job_state(job_id, status="interrupted", percent=0,
                           message="順番待ちの途中で止まりました。「残りの生成を再開」から続けられます。")
        raise
    with _QUEUE_LOCK:
        _QUEUE.remove(job_id)
        _RUNNING["job_id"] = job_id
    ended = None
    try:
        ended = _run_pipeline_body(job_id, *args, **kwargs)
    finally:
        next_job = None
        try:
            # 枠を渡す直前に次の件名を控え、通知用の読み取りに失敗しても次の回に枠を渡す。
            next_job = (generation_board()["waiting"] or [None])[0]
        except Exception as exc:
            logging.warning("Could not prepare the studio queue summary: %s", type(exc).__name__)
        finally:
            with _QUEUE_LOCK:
                _RUNNING["job_id"] = None
                job_control.clear(OUTPUT_DIR / job_id)
            slot.release()
        try:
            if ended != "cancelled":  # 自分で止めた回は知らせない（完成した回に戻った時も）
                _notify_job_done(job_id, next_job)
        except Exception as e:
            print(f"  [notify] 完了の知らせを送れませんでした: {type(e).__name__}", flush=True)


# ====== 完了の知らせ（Chatwork） ======
# 回が終わったら、そのチャンネルの Chatwork の部屋（channels.json の chatwork_room_id）へ知らせる。
# 送信用の鍵は Render の環境変数 CHATWORK_BOT_API_TOKEN（原稿スタジオと同じボット）、無ければ CHATWORK_API_TOKEN。
# どちらも無ければ知らせず、ログに1行残す（2026-11-20：鍵が無くて黙って送らず、一度も届いていなかった）。
PUBLIC_BASE_URL = os.environ.get("SENTENCE_PUBLIC_URL", "https://sozai.apprendre.jp").rstrip("/")


def _shown_title(state: dict, fallback: str = "") -> str:
    """画面と知らせに出す題。1つの案件を章ごとに作る図解の回は、この回の題（AI が原稿から決めた題）も添えて見分ける。"""
    title = state.get("title") or state.get("title_override") or fallback
    own = state.get("diagram_title") or ""
    return f"{title}｜{own}" if title and own and own != title else title or own


def _job_done_message(job_id: str, state: dict, rows: list, next_job: Optional[dict]) -> str:
    title = _shown_title(state, job_id)
    creator = f"（{state['creator']}さん）" if state.get("creator") else ""
    url = f"{PUBLIC_BASE_URL}/progress/{job_id}"
    if state.get("status") == "completed":
        flagged = sum(1 for r in rows if r.get("verify_issue"))
        failed, simple, planned = state.get("failed") or 0, state.get("simple_prompts") or 0, state.get("images_planned")
        count = f"画像 {state.get('generated', 0)} 枚（全 {state.get('total_sentences', 0)} 文）"
        if planned:  # 図解モードは1か所に2〜3案を作る。場面の数だけでは、欠けた案に気づけない
            count, failed = f"画像 {state['images_saved']} 枚（予定 {planned} 枚）", planned - state["images_saved"]
        body = (f"[info][title]🤖 素材スタジオ：「{title}」ができました{creator}[/title]"
                + count
                + (f"・要確認⚠ {flagged} 枚" if flagged else "")
                + (f"・描けなかった {failed} 枚" if failed else "")
                + "".join(f"\n描けなかった理由：{text}" for text in (image_errors.reasons(rows) if failed else []))
                + (f"\nAIの指示文が間に合わず、簡易の指示で描いた絵が {simple} 枚あります。" if simple else "")
                + f"\n{url}")
    else:
        body = (f"[info][title]🤖 素材スタジオ：「{title}」が途中で止まりました{creator}[/title]"
                f"{str(state.get('message') or '')[:200]}\n画面の「残りの生成を再開」から続きを作れます。\n{url}")
    if next_job and not next_job.get("trial") and next_job.get("channel") != get_channel(state.get("channel_id", "")).get("name"):
        body += "\n続けて、順番待ちの次の回を始めます。"  # ほかのチャンネルの部屋に、題と名前を出さない
    elif next_job and not next_job.get("trial"):
        who = f"（{next_job['creator']}さん）" if next_job.get("creator") else ""
        body += f"\n続けて順番待ちの「{next_job['title']}」{who}を始めます。"
    return body + "[/info]"


def _notice_token() -> str:
    return (os.environ.get("CHATWORK_BOT_API_TOKEN", "").strip()
            or os.environ.get("CHATWORK_API_TOKEN", "").strip())


def _notice_room(state: dict) -> str:
    """その回のチャンネルの Chatwork の部屋（channels.json の chatwork_room_id）。無ければ空文字。"""
    room = str((get_channel(state.get("channel_id", "")).get("defaults") or {}).get("chatwork_room_id") or "")
    return room if room.isdigit() else ""


def _notify_job_done(job_id: str, next_job: Optional[dict] = None) -> bool:
    state = _get_job_state(job_id)
    if state.get("status") not in ("completed", "error"):
        return False
    if channel_diagrams.trial(state):
        print(f"  [notify] 試しの図解の回なので、部屋へは知らせません（{job_id}）", flush=True)
        return False
    rows = load_json(OUTPUT_DIR / job_id / "rows_progress.json", {"rows": []}).get("rows", [])
    return _post_notice(_notice_room(state), _job_done_message(job_id, state, rows, next_job), job_id)


def _post_notice(room: str, body: str, about: str) -> bool:
    """Chatwork の部屋へ1通送る。鍵か部屋が無い時は、理由をログに残して False（通信の失敗は例外のまま返す）。"""
    token = _notice_token()
    if not token or not room:
        why = "送信の鍵（CHATWORK_BOT_API_TOKEN）が無い" if not token else "チャンネルに Chatwork の部屋が無い"
        print(f"  [notify] {why}ため、知らせを送りませんでした（{about}）", flush=True)
        return False
    import urllib.parse
    import urllib.request
    req = urllib.request.Request(
        f"https://api.chatwork.com/v2/rooms/{room}/messages",
        data=urllib.parse.urlencode({"body": body}).encode("utf-8"),
        headers={"X-ChatWorkToken": token}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as res:
        return 200 <= res.status < 300


def _set_job_card(job_id: str) -> None:
    """案件（Trello カード）を、このジョブの AI 呼び出しの記録に付ける。

    PC のワーカーの記録 routing.jsonl に残り、制作の進行ハブが案件に結び付ける（2026-10-22）。
    記録のための付け足しなので、読めなくてもジョブは止めない。"""
    try:
        import subscription_runtime
        context = material_store.read(OUTPUT_DIR / job_id / "material_context.json") or {}
        subscription_runtime.JOB_ID.set(job_id)
        subscription_runtime.set_card(context.get("trello_url") if isinstance(context, dict) else "")
    except Exception as exc:
        print(f"[card] 案件のカードを付けられませんでした（処理は続けます）: {type(exc).__name__}", flush=True)


@memory_watch.phase("generation")
def _run_pipeline_body(job_id: str, manuscript_text: str, user_instructions: str,
                         concurrency: int, provider: str, openai_quality: str,
                         skip_decorative: bool, style_preset: str,
                         web_image_count: int, max_diagrams: int, route_mode: str,
                         worldview_desc: str = "", verify_diagrams: bool = True,
                         channel_id: str = "default", ch_keys: dict = None,
                         character_ref_path: str = "",
                         title_override: str = "", fact_context: str = "",
                         resume: bool = False, openai_model: str = "", profile_override: dict = None):
    job_dir = OUTPUT_DIR / job_id
    ch_keys = ch_keys or {}
    # Nano Banana の考える量・大きさ（原稿入力で選んだ時だけ。回の状態に保存してあるので再開でも同じ）
    _saved_state = _get_job_state(job_id) or {}
    gemini_opts = gemini_options(_saved_state.get("gemini_thinking_level"), _saved_state.get("gemini_image_size"))
    _gemini_label = gemini_options_label(_saved_state.get("gemini_thinking_level"), _saved_state.get("gemini_image_size"))
    provider_label = ((f"nanobanana (Gemini・{_gemini_label})" if _gemini_label else "nanobanana (Gemini)")
                      if provider == PROVIDER_NANOBANANA else f"gpt-image ({openai_quality})")
    try:
        # サブスク使用量台帳用のチャンネルコンテキスト (2026-08-11 チャンネル別管理)
        from utils import set_subsk_channel
        set_subsk_channel(channel_id)
        _set_job_card(job_id)
        _set_job_state(job_id, status="running", phase=0, cancel_requested_at="",
                       message="再開しています..." if resume else "開始しています...", percent=0)
        _add_log(job_id, "system",
                 ("ジョブを再開します（完了済みの成果物は再利用）: " if resume else "ジョブ ") +
                 f"{job_id} （ch={channel_id} / {provider_label} / 並列 {concurrency} / style={style_preset} / route={route_mode} / Web画像 {web_image_count}）")

        def on_progress(phase, msg, pct):
            import job_control
            if job_control.requested(job_dir):
                return  # 「止めています…」の表示を残す。実際に止めるのは工程の区切り（pipeline._stop_point）
            _set_job_state(job_id, status="running", phase=phase, message=msg, percent=pct)

        def on_log(category, message, detail=""):
            _add_log(job_id, category, message, detail)

        def on_item(info):
            pass  # rows_progress.json 経由でフロントへ

        saved_context = material_store.read(job_dir / "material_context.json") or {}
        defaults = profile_override if profile_override is not None else saved_context.get("profile")
        if defaults is None:
            defaults = get_channel(channel_id).get("defaults") or {}
        # タイプ別プロバイダ: キー未設定の指定は主プロバイダに自動代替（ジョブを止めない）
        _effective_tp, _tp_notes = _effective_type_providers(defaults, ch_keys)
        for _n in _tp_notes:
            _add_log(job_id, "system", f"タイプ別プロバイダ代替: {_n}")
        pipeline = SentencePipeline(
            manuscript_text=manuscript_text,
            output_dir=job_dir,
            user_instructions=user_instructions,
            concurrency=concurrency,
            provider=provider,
            openai_quality=openai_quality,
            openai_model=openai_model or None,
            **gemini_opts,
            style_preset=style_preset,
            worldview_desc=worldview_desc,
            verify_diagrams=verify_diagrams,
            channel_id=channel_id,
            anthropic_key=ch_keys.get("anthropic", ""),
            gemini_key=ch_keys.get("gemini", ""),
            openai_key=ch_keys.get("openai", ""),
            character_ref_path=character_ref_path,
            skip_decorative=skip_decorative,
            web_image_count=web_image_count,
            # Preserve the original routing of jobs saved before this option existed.
            auto_web_photos=channel_id != "roshia" or _saved_state.get("auto_web_photos", True),
            max_diagrams=max_diagrams,
            route_mode=route_mode,
            chart_engine=defaults.get("chart_engine", "ai"),
            chart_ai_restyle=bool(defaults.get("chart_ai_restyle", False)),
            chart_research=bool(defaults.get("chart_research", False)),
            chart_research_max=int(defaults.get("chart_research_max", 5) or 0),
            allow_charts=defaults.get("allow_charts", True),
            map_engine=defaults.get("map_engine", "ai"),
            allow_maps=defaults.get("allow_maps", False),
            intro_visual_boost=defaults.get("intro_visual_boost", 0),
            map_route_limit=defaults.get("map_route_limit", 0),
            realistic_route_min=defaults.get("realistic_route_min", 0),
            no_image_text=defaults.get("no_image_text", False),
            photo_source=defaults.get("photo_source", "web"),
            web_search_profile=defaults.get("web_search_profile", ""),
            max_web_image_reuse=defaults.get("max_web_image_reuse", 2),
            type_providers=_effective_tp,
            beat_mode=bool(defaults.get("beat_mode", False)),
            chars_per_sec=defaults.get("chars_per_sec", 5.5),
            chart_theme=defaults.get("chart_theme"),
            generation_batch_size=defaults.get("generation_batch_size", 0),
            generation_batch_mode=defaults.get("generation_batch_mode", "block"),
            router_concurrency=defaults.get("router_concurrency", 2),
            title_override=title_override,
            fact_context=fact_context,
            resume=resume,
            build_source_pack=bool(defaults.get("build_source_pack", False)),
            source_videos_per_chapter=defaults.get("source_videos_per_chapter", 3),
            style_lock=bool(defaults.get("style_lock", False)),
            allow_ai_realphoto=bool(defaults.get("allow_ai_realphoto", True)),
            realphoto_after_photo=bool(defaults.get("realphoto_after_photo", False)),
            style_check=bool(defaults.get("style_check", False)),
            limb_check=bool(defaults.get("limb_check", False)),
            coverage_mode=defaults.get("coverage_mode", "legacy"),
            progress_callback=on_progress,
            log_callback=on_log,
            item_callback=on_item,
            # 題は分かった時点で残す。終わりにだけ入れていた時は、作っている間も止まった後も「題を分析中」か番号だけだった（2026-12-24）
            title_callback=lambda title, **more: _set_job_state(job_id, title=title, **more),
        )
        diagram_settings = _saved_state.get("diagram_options")
        if diagram_settings != saved_context.get("generation_settings", {}).get("diagram_options"):
            raise ValueError("保存した図解設定を確認できません。別の設定での生成を止めました。")
        if diagram_settings:
            from diagram_production import run_diagram
            manifest = run_diagram(pipeline, diagram_settings)
        else:
            manifest = pipeline.run()
        from job_recovery import completed_state
        _set_job_state(job_id, **completed_state(manifest))
        _add_log(job_id, "system",
                 f"全フェーズ完了（成功 {manifest['generated']} / 失敗 {manifest['failed']}）")
        import job_control
        if job_control.requested(job_dir):
            # 止める指示の時には、もう作り残しが無かった。「停止済み」にすると、完成したのに再開を案内してしまう
            _add_log(job_id, "system", "止める指示の前に、すべて作り終えていました")
    except Exception as e:
        import job_control
        if isinstance(e, job_control.JobCancelled) or job_control.requested(job_dir):
            _finish_cancelled_job(job_dir, job_id)
            return "cancelled"
        import traceback
        traceback.print_exc()
        if _back_to_finished(job_id, "残りの絵は描けませんでした。" + image_errors.run_message(e)):
            _add_log(job_id, "error", "描けなかった絵を描く途中で止まりました", str(e)[:300])
            return
        try:
            rows_path = job_dir / "rows_progress.json"
            snap = load_json(rows_path, {"rows": []})
            dirty = False
            for r in snap.get("rows", []):
                if r.get("status") in ("generating", "pending") and r.get("display") == "image":
                    r["status"] = "failed"
                    r["error"] = f"ジョブ中断: {str(e)[:120]}"
                    dirty = True
            if dirty:
                material_store.save(rows_path, snap, indent=None)
        except Exception:
            pass
        _set_job_state(job_id, status="error", message=image_errors.run_message(e), percent=0)
        _add_log(job_id, "error", "パイプライン実行エラー", str(e)[:300])


def _staff_project(project_id: str):
    """スタッフの画面で使う案件。試しの図解の案件は、番号を渡されても使わない（図解の入口と同じく、案件なしとして扱う）。"""
    project = material_store.get_project(OUTPUT_ROOT, project_id)
    return None if project.get("trial") else project


# ====== ルート ======
@app.route("/")
@login_required
def index():
    selected_channel = request.args.get("channel_id", "")
    if selected_channel and selected_channel not in {c["id"] for c in load_channels()}:
        return "チャンネルを選び直してください", 400
    selected_project = None
    project_id = request.args.get("project_id", "")
    if project_id:
        try:
            selected_project = _staff_project(project_id)
            if selected_project:
                if selected_channel and selected_channel != selected_project["source_channel_id"]:
                    return "案件とチャンネルが一致しません", 409
                selected_channel = selected_project["source_channel_id"]
        except ValueError as exc:
            return str(exc), 404
    past_jobs = []
    if OUTPUT_DIR.exists():
        for d in sorted(OUTPUT_DIR.iterdir(), reverse=True):
            if len(past_jobs) >= 30:
                break
            if not d.is_dir() or production_history.retired(d):
                continue
            manifest = load_json(d / "manifest.json", {})
            job_state = load_json(d / "job.json", {})
            if not manifest and not job_state:
                continue
            # シーン直しつくーるの出力は一括生成用の /progress では開けない。
            # 最近のジョブには通常のセンテンス生成ジョブだけを表示する。
            if manifest.get("tool") == "scene_fix" or d.name.startswith("scene_fix_"):
                continue
            ch_id = manifest.get("channel_id", job_state.get("channel_id", ""))
            if (selected_channel and ch_id != selected_channel or channel_diagrams.trial(job_state)
                    or not channel_access.may_job(sys.modules[__name__], d.name)):
                continue
            past_jobs.append({
                "id": d.name,
                "title": manifest.get("title") or job_state.get("title") or job_state.get("title_override") or d.name,
                "status": job_state.get("status", "unknown"),
                "generated": manifest.get("generated", job_state.get("generated", 0)),
                "total": manifest.get("total_sentences", job_state.get("total_sentences", 0)),
                "channel": ch_id,
                "date": d.name[:8] if len(d.name) >= 8 else "",
                # 未完了（manifest 無し）かつ原稿が残っていれば途中から再開できる
                "resumable": (not manifest) and (d / "manuscript.txt").exists()
                             and job_state.get("status") in {"error", "failed", "interrupted", "cancelled"},
            })
    # 各チャンネルのキー設定状況（UI 表示用）
    channels = [c for c in load_channels() if channel_access.may(c["id"])]
    for c in channels:
        if selected_project and c["id"] == selected_channel:
            c["defaults"] = selected_project["profile"]
        c["_every_scene"] = scene_plan.draws_every_scene(c.get("defaults") or {})
        keys = resolve_channel_keys(c)
        c["_has_gemini"] = bool(keys["gemini"])
        c["_has_openai"] = bool(keys["openai"])
        c["_has_anthropic"] = bool(keys["anthropic"])
    # 選択肢は画像キーのあるチャンネルだけ（「共通」など使えない部屋を最初に出して
    # 「APIキー未設定」の警告から始まるのを防ぐ）。1つも無ければ全部出して警告を見せる。
    usable = [c for c in channels if c["_has_gemini"] or c["_has_openai"]]
    form_channels = [c for c in channels if c["id"] == selected_channel] if selected_channel else (usable or channels)
    initial_defaults = form_channels[0]["defaults"] if form_channels else {}
    initial_model = resolve_openai_image_model(initial_defaults.get("openai_image_model"))
    return render_template(
        "upload.html",
        openai_image_models=[{"id": m, "label": l} for m, l in OPENAI_IMAGE_MODEL_CHOICES],
        default_openai_model=resolve_openai_image_model(),
        initial_model=initial_model,
        initial_quality=_initial_openai_quality(initial_model, initial_defaults),
        past_jobs=past_jobs[:30],
        channels=form_channels,
        selected_channel=selected_channel,
        studio_channel=material_store.ALIASES.get(selected_channel),
        material_project=selected_project,
        board=generation_board(),
        has_anthropic=bool(os.environ.get("ANTHROPIC_API_KEY")),
        has_gemini=bool(os.environ.get("GEMINI_API_KEY")),
        has_openai=bool(os.environ.get("OPENAI_API_KEY")),
    )


def _scene_fix_variant_hint(route: str, variant_no: int) -> str:
    diagram_hints = [
        "Variant A: causal flow diagram, left-to-right, cause -> mechanism -> result.",
        "Variant B: relationship map, center-out, main subject in the center with 3 connected nodes.",
        "Variant C: comparison diagram, two balanced sides with a small conclusion.",
        "Variant D: process diagram, three steps connected by arrows.",
        "Variant E: minimal bold infographic, few large shapes and strong reading path.",
    ]
    realphoto_hints = [
        "Variant A: wide documentary news still, establishes the real-world scene.",
        "Variant B: medium shot with people, workplace, meeting, street, or institution context.",
        "Variant C: close-up of a relevant object, document, facility, product, or symbolic real detail.",
        "Variant D: cinematic editorial photograph with strong composition and natural lighting.",
        "Variant E: neutral documentary scene with more empty space for editing.",
    ]
    illustration_hints = [
        "Variant A: symbolic flat illustration with clear foreground subject.",
        "Variant B: infographic-style illustration with arrows and simple icons.",
        "Variant C: scene-based educational illustration with a human-scale context.",
        "Variant D: minimal icon composition with strong negative space.",
        "Variant E: editorial explainer illustration, calm and serious tone.",
    ]
    table = {
        "diagram": diagram_hints,
        "realphoto": realphoto_hints,
        "illustration": illustration_hints,
    }.get(route, diagram_hints)
    return table[(variant_no - 1) % len(table)]


def _scene_fix_mode_instruction(mode: str) -> str:
    table = {
        "balanced": "Create distinct options with different composition choices while keeping the same factual meaning.",
        "more_clear": "Prioritize clarity over decoration. Use a simple structure, strong hierarchy, and an obvious reading order.",
        "less_text": "Reduce text volume. Use only the few most important words from the source sentence and let the composition explain the idea.",
        "more_real": "Make the scene more realistic and usable as video material. Prefer concrete setting, natural light, and editorial restraint.",
        "same_style": "Use the attached reference image as the style/composition anchor. Keep the original direction and make controlled improvements only.",
    }
    return table.get(mode, table["balanced"])


def _scene_fix_allowed_terms(sentence: str, route: str) -> list:
    """シーン直し用の画像内テキスト候補。原稿にある語だけを許可する。"""
    try:
        from prompter import _auto_extract_terms, _limit_allowed_terms
        return _limit_allowed_terms(
            _auto_extract_terms(sentence),
            sentence,
            allow_connectors=False,
        )
    except Exception:
        return []


def _style_lock_text_for(defaults: dict, manifest: Optional[dict] = None, job_state: Optional[dict] = None) -> str:
    """世界観ロックの設定文（チャンネル設定 style_lock が無ければ空）。

    ロック付きで作ったジョブは、そのジョブに保存した世界観で描き直す（同じ回の画像と揃える）。
    世界観モードOFFで作ったジョブ（保存値が空）にはロックを掛けない。
    ロック導入前のジョブは、チャンネルの現在の世界観で描き直す。
    """
    defaults = defaults or {}
    if not defaults.get("style_lock"):
        return ""
    sources = [s for s in (manifest, job_state) if isinstance(s, dict)]
    saved = next(((s.get("worldview_desc") or "").strip() for s in sources if "worldview_desc" in s), None)
    if saved == "":
        return ""
    if saved and any(s.get("style_lock") for s in sources):
        return saved
    return (defaults.get("worldview_desc") or "").strip()


def _job_defaults(job_dir: Path, channel: dict) -> dict:
    """Keep the chosen project look for resume and legacy regeneration controls."""
    context = material_store.read(job_dir / "material_context.json") or {}
    if context.get("source_channel_id") == channel.get("id") and isinstance(context.get("profile"), dict):
        return dict(context["profile"], **context.get("generation_settings", {}))
    return channel.get("defaults", {}) or {}


def _build_scene_fix_prompt(sentence: str, route: str, variant_no: int, extra: str, defaults: dict,
                            fix_mode: str = "balanced", style_locked: bool = False) -> str:
    """1シーン修正用の複数案プロンプト。制約は軽く、でも事実は増やさない。

    style_locked=True（世界観ロック）のときは、画風・色の指定を generator が世界観の設定文で
    付けるため、ここでは画風の語を足さない（「真面目・可愛くしない」等は世界観と食い違う）。
    """
    hint = _scene_fix_variant_hint(route, variant_no)
    worldview = (defaults.get("worldview_desc") or "").strip()
    user_instructions = (defaults.get("user_instructions") or "").strip()
    route_rule = {
        "diagram": (
            "Create a clear educational diagram. The priority is comprehension: one visual goal, "
            "a clear reading path, 3-5 connected elements, arrows/lines that explain relationships, "
            "not isolated keyword cards."
        ),
        "realphoto": (
            "Create a photorealistic documentary image. No Japanese labels, no infographic UI, "
            "no flat illustration. It should look like a usable editorial/video material still."
        ),
        "illustration": (
            "Create one clear educational illustration of the scene. It can use symbols and simple arrows."
            if style_locked else
            "Create a serious educational illustration. It can use symbols and simple arrows, "
            "but should not become cute, childish, or decorative."
        ),
    }.get(route, "Create a clear educational image.")
    zukai = zukai_style.is_zukai(defaults.get("style_preset"))
    if zukai and route == "illustration" and not style_locked:
        # ロシアの「図解スタジオと同じ絵」（2026-12-09）: 絵のタッチを内容に合わせて選ぶ（図解スタジオと同じ）
        route_rule = zukai_style.SCENE_FIX_ILLUSTRATION_EN
    parts = [
        route_rule,
        hint,
        "Fix mode: " + _scene_fix_mode_instruction(fix_mode),
        f"Source sentence: {sentence}",
        "Do not add new factual claims, names, countries, dates, numbers, or entities that are not supported by the sentence.",
        "Make it suitable as one scene in an educational video.",
    ]
    if route == "diagram":
        parts.append(
            "For labels: use only short factual labels that appear in the source sentence. Do not display generic structural labels such as 原因, 結果, 背景, 影響, 依存, 対立, 比較, 流れ unless that exact word appears in the sentence and is explicitly allowed. Express structure with arrows, grouping, placement, and line direction instead."
        )
    if route == "realphoto" and defaults.get("realphoto_after_photo"):
        parts.append(STAND_IN_PHOTO_RULE)
    if user_instructions:
        parts.append("Channel quality instructions: " + user_instructions[:1000])
    if worldview and route in ("diagram", "illustration") and not style_locked:
        parts.append("Visual world / tone: " + worldview[:1000])
    elif zukai and not style_locked:
        parts.append(zukai_style.SCENE_FIX_WORLD_EN)
    if extra:
        parts.append("Editor request: " + extra[:800])
    return "\n".join(parts)


def _save_scene_fix_reference(job_dir: Path):
    f = request.files.get("reference_image")
    if not f or not f.filename:
        return None
    suffix = Path(f.filename).suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
        return None
    ref_dir = job_dir / "reference"
    ref_dir.mkdir(parents=True, exist_ok=True)
    path = ref_dir / f"source{suffix}"
    f.save(path)
    return path


def _scene_fix_character_ref(defaults: dict, route: str) -> Optional[str]:
    """「1場面を手直し」で渡す先生の見本（チャンネル設定 character_ref）。無いチャンネルと実写は None。

    この画面だけ見本を渡しておらず、先生が別人になっていた（2026-12-22 社長）。
    """
    reference = (defaults.get("character_ref") or "").strip()
    if route == "realphoto" or not reference or not (PROJECT_ROOT / reference).exists():
        return None
    return str(PROJECT_ROOT / reference)


@app.route("/scene-fix")
@login_required
def scene_fix_page():
    channels = [c for c in load_channels() if channel_access.may(c["id"])]
    selected_channel = request.args.get("channel_id", "")
    if selected_channel and not any(c.get("id") == selected_channel for c in channels):
        return "チャンネルが見つかりません", 400
    for c in channels:
        keys = resolve_channel_keys(c)
        c["_has_gemini"] = bool(keys["gemini"])
        c["_has_openai"] = bool(keys["openai"])
        c["_has_anthropic"] = bool(keys["anthropic"])
    return render_template(
        "scene_fix.html",
        channels=channels,
        selected_channel=selected_channel,
        providers=VALID_PROVIDERS,
    )


@app.route("/api/scene-fix", methods=["POST"])
@login_required
def api_scene_fix():
    """1センテンスから4〜5案を生成する個別修正ツール。"""
    from generator import run_parallel_generation, PROVIDER_NANOBANANA

    sentence = (request.form.get("sentence") or "").strip()
    if len(sentence) < 3:
        return jsonify({"ok": False, "error": "センテンスを入力してください"}), 400
    if refused := _no_room():
        return refused
    route = (request.form.get("route") or "diagram").strip()
    if route not in ("diagram", "realphoto", "illustration"):
        return jsonify({"ok": False, "error": "画像タイプが不正です"}), 400
    try:
        variant_count = int(request.form.get("variant_count") or 4)
    except ValueError:
        variant_count = 4
    variant_count = max(1, min(5, variant_count))

    channel_id = request.form.get("channel_id", "default")
    channel = get_channel(channel_id)
    channel_id = channel.get("id", "default")
    ch_keys = resolve_channel_keys(channel)
    defaults = channel.get("defaults", {}) or {}
    style_preset = defaults.get("style_preset", "flat_infographic")
    if style_preset not in VALID_STYLES:
        style_preset = "flat_infographic"

    provider = (request.form.get("provider") or "auto").strip()
    if provider == "auto":
        type_providers, _ = _effective_type_providers(defaults, ch_keys)  # キー未設定指定は代替
        provider = type_providers.get(route) or defaults.get("provider") or PROVIDER_NANOBANANA
    if provider not in VALID_PROVIDERS:
        provider = PROVIDER_NANOBANANA
    openai_model = resolve_openai_image_model(request.form.get("openai_model"), defaults.get("openai_image_model"))
    openai_quality = _initial_openai_quality(openai_model, defaults, (request.form.get("openai_quality") or "").strip())
    scene_gemini_opts = gemini_options(request.form.get("gemini_thinking_level"), request.form.get("gemini_image_size"))
    fix_mode = (request.form.get("fix_mode") or "balanced").strip()
    if fix_mode not in ("balanced", "more_clear", "less_text", "more_real", "same_style"):
        fix_mode = "balanced"
    extra = (request.form.get("extra_instruction") or "").strip()
    # 世界観ロック（チャンネル設定）。実写(realphoto)には generator 側で掛からない。
    style_lock_text = _style_lock_text_for(defaults)

    job_id = f"scene_fix_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"
    job_dir = OUTPUT_DIR / job_id
    images_dir = job_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    reference_image_path = _save_scene_fix_reference(job_dir)

    character_ref = _scene_fix_character_ref(defaults, route)
    # 元画像を添えた時は、先生を描く依頼の時だけ見本も渡す（素材画面の手直しと同じ。いつも渡すと
    # 一般の人まで先生の顔になる・2026-11-19）。追加指示に人の話が無ければ、センテンスで見分ける。
    subject = edit_subject(extra)
    if subject == "source" and "先生" not in extra and "教授" not in extra:  # 「先生を消して」はそのまま
        subject = edit_subject(sentence)
    source_character_ref = character_ref if subject == "professor" else None

    allowed_terms = _scene_fix_allowed_terms(sentence, route)
    prompts = []
    for i in range(1, variant_count + 1):
        prompts.append({
            "index": i,
            "prompt": _build_scene_fix_prompt(sentence, route, i, extra, defaults, fix_mode=fix_mode,
                                              style_locked=bool(style_lock_text)),
            "type": route,
            "section": "シーン直し",
            "excerpt": sentence,
            "keypoint": sentence[:30],
            "allowed_terms": allowed_terms if route in ("diagram", "illustration") else [],
            "style": style_preset,
            "character": False,
            "edit_source": bool(reference_image_path),
        })

    events = []
    def on_progress(ev):
        events.append(ev)

    try:
        results = run_parallel_generation(
            prompts=prompts,
            channel_id=channel_id,
            output_dir=images_dir,
            provider=provider,
            gemini_api_key=ch_keys.get("gemini") or None,
            openai_api_key=ch_keys.get("openai") or None,
            openai_quality=openai_quality,
            openai_model=openai_model,
            concurrency=min(variant_count, 3),
            style_preset=style_preset,
            progress_callback=on_progress,
            **scene_gemini_opts,
            reference_image_path=source_character_ref if reference_image_path else character_ref,
            edit_image_path=str(reference_image_path) if reference_image_path else None,
            style_lock_text=style_lock_text,
        )
        # 参照画像つきの編集生成は provider 側の制約で全滅することがある。
        # 生成ボタン自体は止めず、通常生成へ自動フォールバックする。
        if reference_image_path and not any(r.get("success") or r.get("error") == BLACK_BACKGROUND_MESSAGE
                                            for r in results):
            events.append({
                "status": "fallback",
                "message": "参照画像つき生成が失敗したため、通常生成に切り替えました",
            })
            fallback_prompts = [{**p, "edit_source": False} for p in prompts]
            results = run_parallel_generation(
                prompts=fallback_prompts,
                channel_id=channel_id,
                output_dir=images_dir,
                provider=provider,
                gemini_api_key=ch_keys.get("gemini") or None,
                openai_api_key=ch_keys.get("openai") or None,
                openai_quality=openai_quality,
                openai_model=openai_model,
                concurrency=min(variant_count, 3),
                style_preset=style_preset,
                progress_callback=on_progress,
                **scene_gemini_opts,
                reference_image_path=character_ref,
                style_lock_text=style_lock_text,
            )
    except Exception as e:
        logging.warning("Scene fix failed: %s", str(e)[:300])
        return jsonify({"ok": False, "error": image_errors.plain(e)}), 500

    variants = []
    for r in results:
        filename = r.get("filename") if r.get("success") else ""
        variants.append({
            "index": r.get("index"),
            "ok": bool(r.get("success")),
            "filename": filename,
            "url": f"/results/{job_id}/images/{filename}" if filename else "",
            "error": image_errors.plain(r["error"]) if r.get("error") else "",
            "provider": r.get("provider", provider),
            "variant_hint": _scene_fix_variant_hint(route, int(r.get("index") or 1)),
        })

    manifest = {
        "tool": "scene_fix",
        "job_id": job_id,
        "channel_id": channel_id,
        "route": route,
        "provider": provider,
        "openai_model": openai_model,
        "openai_quality": openai_quality,
        "gemini_thinking_level": scene_gemini_opts.get("gemini_thinking_level", ""),
        "gemini_image_size": scene_gemini_opts.get("gemini_image_size", ""),
        "style_preset": style_preset,
        "style_lock": bool(style_lock_text),
        "fix_mode": fix_mode,
        "reference_image": f"reference/{reference_image_path.name}" if reference_image_path else "",
        "sentence": sentence,
        "extra_instruction": extra,
        "allowed_terms": allowed_terms,
        "variants": variants,
        "events": events[-30:],
        "created_at": datetime.now().isoformat(),
    }
    material_store.save(job_dir / "manifest.json", manifest)
    (job_dir / "scene.txt").write_text(sentence, encoding="utf-8")

    return jsonify({"ok": True, **manifest})


@app.route("/api/scene-fix/<job_id>/revise", methods=["POST"])
@login_required
def api_scene_fix_revise(job_id):
    """生成済みの案を元画像として、追加指示でさらに1枚だけ修正する。"""
    from generator import run_parallel_generation, PROVIDER_NANOBANANA

    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return jsonify({"ok": False, "error": "ジョブが見つかりません"}), 404
    manifest_path = job_dir / "manifest.json"
    manifest = load_json(manifest_path, {})
    try:
        source_index = int(request.form.get("index") or 0)
    except ValueError:
        source_index = 0
    instruction = (request.form.get("instruction") or "").strip()
    if len(instruction) < 2:
        return jsonify({"ok": False, "error": "修正指示を入力してください"}), 400

    variants = manifest.get("variants", [])
    variant = next((v for v in variants if int(v.get("index") or 0) == source_index), None)
    if not variant or not variant.get("ok") or not variant.get("filename"):
        return jsonify({"ok": False, "error": "修正元の画像が見つかりません"}), 400

    images_dir = job_dir / "images"
    source_image = (images_dir / Path(str(variant.get("filename"))).name).resolve()
    try:
        source_image.relative_to(images_dir.resolve())
    except ValueError:
        return jsonify({"ok": False, "error": "修正元の画像パスが不正です"}), 400
    if not source_image.exists():
        return jsonify({"ok": False, "error": "修正元の画像ファイルがありません"}), 404

    channel_id = manifest.get("channel_id", "default")
    channel = get_channel(channel_id)
    ch_keys = resolve_channel_keys(channel)
    defaults = channel.get("defaults", {}) or {}
    route = manifest.get("route", "diagram")
    if route not in ("diagram", "realphoto", "illustration"):
        route = "diagram"
    provider = manifest.get("provider") or PROVIDER_NANOBANANA
    if provider not in VALID_PROVIDERS:
        provider = PROVIDER_NANOBANANA
    style_preset = manifest.get("style_preset") or defaults.get("style_preset", "flat_infographic")
    if style_preset not in VALID_STYLES:
        style_preset = "flat_infographic"
    openai_quality = manifest.get("openai_quality") or defaults.get("openai_quality", "medium")
    if openai_quality not in ("low", "medium", "high"):
        openai_quality = "medium"
    openai_model = resolve_openai_image_model(manifest.get("openai_model"), defaults.get("openai_image_model"))

    if refused := _no_room():
        return refused
    with material_store.LOCK:
        # 版の番号を先に取る。描いている間に、ほかの案の修正や採用が保存されてもよいように（2026-12-23）
        taken = material_store.read(manifest_path, {})  # 読めない時は止まる（空のまま保存すると、案の一覧が消える）
        numbers = taken.setdefault("revision_numbers", {})
        revision_no = 1 + max(int(numbers.get(str(source_index)) or 0),
                              sum(1 for r in taken.get("revisions", []) if int(r.get("source_index") or 0) == source_index))
        numbers[str(source_index)] = revision_no
        material_store.save(manifest_path, taken)
    revised_index = f"{source_index}_rev{revision_no}"
    sentence = manifest.get("sentence", "")
    base_extra = manifest.get("extra_instruction", "")
    extra = (base_extra + "\n" + "Further editor revision: " + instruction).strip()
    # 世界観ロック: ロック導入前に作った案（manifest に style_lock が無い）は従来どおり
    style_lock_text = _style_lock_text_for(defaults) if manifest.get("style_lock", False) else ""
    prompt = _build_scene_fix_prompt(
        sentence,
        route,
        source_index,
        extra,
        defaults,
        fix_mode="same_style",
        style_locked=bool(style_lock_text),
    )
    prompt = (
        "Refine the attached generated image. Keep the useful parts of the current composition, "
        "but apply the editor revision exactly. Do not introduce unsupported facts.\n"
        + prompt
    )

    entry = {
        "index": revised_index,
        "prompt": prompt,
        "type": route,
        "section": "シーン直し 再修正",
        "excerpt": sentence,
        "keypoint": sentence[:30],
        "allowed_terms": manifest.get("allowed_terms", []) if route in ("diagram", "illustration") else [],
        "style": style_preset,
        "character": False,
        "edit_source": True,
        # 案の再修正も、今回の依頼だけを元画像に当てる（素材画面の手直しと同じ・2026-11-19）
        "edit_mode": "instruction_only",
        "edit_instruction": instruction,
    }
    if edit_brief.wanted(style_lock_text) and route != "realphoto":
        # 素材選びの手直しと同じく、絵を見て書いた指示も渡す（2026-12-30 カラクリ）
        entry["edit_brief"] = edit_brief.write(source_image, instruction, sentence=sentence, channel=channel_id, job_id=job_id)

    try:
        results = run_parallel_generation(
            prompts=[entry],
            channel_id=channel_id,
            output_dir=images_dir,
            provider=provider,
            gemini_api_key=ch_keys.get("gemini") or None,
            openai_api_key=ch_keys.get("openai") or None,
            openai_quality=openai_quality,
            openai_model=openai_model,
            concurrency=1,
            style_preset=style_preset,
            # 先生本人を直す依頼の時だけ、generator が元画像の後ろに見本を付ける
            reference_image_path=_scene_fix_character_ref(defaults, route),
            edit_image_path=str(source_image),
            style_lock_text=style_lock_text,
        )
    except Exception as e:
        logging.warning("Scene fix revision failed: %s", str(e)[:300])
        return jsonify({"ok": False, "error": image_errors.plain(e)}), 500

    r = results[0] if results else {}
    if not r.get("success") or not r.get("filename"):
        return jsonify({"ok": False, "error": image_errors.plain(r.get("error"))}), 500

    revised = {
        "source_index": source_index,
        "revision_no": revision_no,
        "index": revised_index,
        "filename": r.get("filename"),
        "url": f"/results/{job_id}/images/{r.get('filename')}",
        "instruction": instruction,
        "provider": r.get("provider", provider),
        "created_at": datetime.now().isoformat(),
    }
    with material_store.LOCK:
        # 描く前に読んだ記録ごと保存すると、その間に終わった別の案の修正と採用が消える。読み直して、この案だけを替える
        manifest = load_json(manifest_path, manifest)
        variant = next(v for v in manifest["variants"] if int(v.get("index") or 0) == source_index)
        manifest.setdefault("revisions", []).append(revised)
        variant["previous_filename"] = variant.get("filename", "")
        variant["filename"] = revised["filename"]
        variant["url"] = revised["url"]
        variant["revision_no"] = revision_no
        variant["revised_at"] = revised["created_at"]
        material_store.save(manifest_path, manifest)

    return jsonify({"ok": True, "job_id": job_id, "variant": variant, "revision": revised})


@app.route("/api/scene-fix/<job_id>")
@login_required
def api_scene_fix_saved(job_id):
    """前に作った案。画面を閉じた・更新した後も、続きから直せる（2026-12-23）。"""
    job_dir = _safe_job_dir(job_id)
    manifest = load_json(job_dir / "manifest.json", {}) if job_dir else {}
    if manifest.get("tool") != "scene_fix":
        return jsonify({"ok": False, "error": "前に作った案が見つかりません。"}), 404
    return jsonify({"ok": True, **{k: manifest.get(k) for k in (
        "job_id", "channel_id", "route", "fix_mode", "sentence", "extra_instruction", "variants", "selected_variant", "created_at")}})


@app.route("/api/scene-fix/<job_id>/select", methods=["POST"])
@login_required
def api_scene_fix_select(job_id):
    """シーン直しの採用案を軽量に記録する。"""
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return jsonify({"ok": False, "error": "ジョブが見つかりません"}), 404
    try:
        index = int(request.form.get("index") or 0)
    except ValueError:
        index = 0
    with material_store.LOCK:
        manifest = load_json(job_dir / "manifest.json", {})
        variant = next((v for v in manifest.get("variants", []) if int(v.get("index") or 0) == index), None)
        if not variant or not variant.get("ok"):
            return jsonify({"ok": False, "error": "採用できる案が見つかりません"}), 400
        selected = {
            "job_id": job_id,
            "selected_index": index,
            "filename": variant.get("filename", ""),
            "url": variant.get("url", ""),
            "selected_at": datetime.now().isoformat(),
        }
        material_store.save(job_dir / "selected_variant.json", selected)
        manifest["selected_variant"] = selected
        material_store.save(job_dir / "manifest.json", manifest)
    return jsonify({"ok": True, **selected})


@app.route("/download/scene-fix/<job_id>")
@login_required
def download_scene_fix_zip(job_id):
    """シーン直しの全案をZIPでダウンロード。"""
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return "結果が見つかりません", 404

    import tempfile
    tmp = tempfile.NamedTemporaryFile(prefix=f"{job_id}_", suffix=".zip", delete=False)
    tmp_path = tmp.name
    tmp.close()

    with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_STORED) as zf:
        for rel in ("manifest.json", "selected_variant.json", "scene.txt"):
            p2 = job_dir / rel
            if p2.exists():
                zf.write(p2, rel)
        images_dir = job_dir / "images"
        if images_dir.exists():
            for img in sorted(images_dir.iterdir()):
                if img.is_file() and img.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    zf.write(img, f"images/{img.name}")
        ref_dir = job_dir / "reference"
        if ref_dir.exists():
            for img in sorted(ref_dir.iterdir()):
                if img.is_file():
                    zf.write(img, f"reference/{img.name}")
        zf.writestr("README.txt", "シーン直しつくーるの生成案一式です。selected_variant.json がある場合は採用案を示します。\n")

    return _send_temp_zip(tmp_path, f"{job_id}_scene_fix.zip")


EXTRA_INSTRUCTIONS_MAX = 1500
EXTRA_INSTRUCTIONS_HEAD = "【この回の画像の指示（チャンネルの指示より優先）】"
CHANNEL_INSTRUCTIONS_HEAD = "【チャンネルの品質指示】"


def _combine_extra_instructions(extra: str, channel_instructions: str) -> str:
    """この回の画像の指示を、チャンネルの品質指示の前に足す（どちらかが空なら、もう一方だけ）。"""
    lines = [line.strip() for line in str(extra or "").strip().splitlines()]
    extra = "\n".join(line for line in lines if line)[:EXTRA_INSTRUCTIONS_MAX]
    channel_instructions = (channel_instructions or "").strip()
    if not extra:
        return channel_instructions
    if not channel_instructions:
        return extra
    return f"{EXTRA_INSTRUCTIONS_HEAD}\n{extra}\n\n{CHANNEL_INSTRUCTIONS_HEAD}\n{channel_instructions}"


def _no_room():
    """保存先の空きが無い時の返事。画像の料金がかかる作業は、始める前に断る（2026-12-23）。"""
    if not studio_operations.ready_after_pressure(sys.modules[__name__]):
        return jsonify(material_store.CAPACITY_ERROR), 507
    return None


_STARTED = OrderedDict()  # 画面が付けた番号 → 受け付けた回（受け付けている途中は None）
_STARTED_LOCK = threading.Lock()


def _started_job(key: str) -> str:
    """同じ番号で受け付けた回。再起動の後も分かるよう、新しい回の記録も見る。"""
    # 日付で始まる名前だけを見る。「scene_fix_…」は名前の順で前に並び、20件を超えると本物の回が隠れる
    names = (d.name for d in OUTPUT_DIR.iterdir() if d.name[:1].isdigit() and d.is_dir()) if OUTPUT_DIR.exists() else ()
    for name in sorted(names, reverse=True)[:20]:
        if load_json(OUTPUT_DIR / name / "job.json", {}).get("start_key") == key:
            return name
    return ""


@app.route("/start", methods=["POST"])
@login_required
def start_job():
    """生成の開始。通信が切れて同じ内容のまま押し直した時は、同じ回を2つ作らず、受け付け済みの回を返す（2026-12-23）。"""
    key = request.form.get("start_key", "")
    if not material_store.ID.fullmatch(key):
        return _start_job("")
    with _STARTED_LOCK:
        known = _STARTED[key] if key in _STARTED else _started_job(key)
        if known and not (OUTPUT_DIR / known).is_dir():
            _STARTED.pop(key, None)  # 始めた後に消した回。もう無い回を開かず、新しく始める
            known = ""
        if known and not channel_access.may_job(sys.modules[__name__], known):
            return jsonify(error="画面を読み込み直してから、もう一度押してください。"), 409
        if known:
            return jsonify(job_id=known, redirect=f"/progress/{known}", repeated=True)
        if key in _STARTED:
            return jsonify(error="同じ原稿を受け付けている途中です。10秒ほど待って、もう一度押してください。"), 409
        _STARTED[key] = None
        while len(_STARTED) > 200:
            _STARTED.popitem(last=False)
    job_id = None
    try:
        response = app.make_response(_start_job(key))
        job_id = (response.get_json(silent=True) or {}).get("job_id")
        return response
    finally:
        with _STARTED_LOCK:
            if job_id:
                _STARTED[key] = job_id
            else:
                _STARTED.pop(key, None)


def _start_job(start_key: str):
    # チャンネル選択 → そのチャンネルの API キーを解決
    channel_id = request.form.get("channel_id", "default")
    if channel_id not in {c["id"] for c in load_channels()}:
        return jsonify(error="チャンネルを選び直してください"), 400
    channel = get_channel(channel_id)
    material_project = None
    diagram = request.form.get("studio_mode") == "diagram"
    options = None
    if diagram:
        import hmac
        expected = session.get("material_csrf", "")
        if not expected or not hmac.compare_digest(expected, request.headers.get("X-Material-CSRF", "")):
            return jsonify(error="画面を再読み込みしてください。"), 403
        try:
            material_project, profile, options = channel_diagrams.validate(sys.modules[__name__], request.form)
        except ValueError as exc:
            return jsonify(error=str(exc)), 409
        channel = dict(channel, defaults=profile)
    elif refused := _no_room():
        return refused
    elif request.form.get("project_id"):
        try:
            material_project = _staff_project(request.form["project_id"])
            if material_project:
                if material_project["source_channel_id"] != channel_id:
                    raise ValueError("案件とチャンネルが一致しません")
                channel = dict(channel, defaults=material_project["profile"])
        except ValueError as exc:
            return jsonify(error=str(exc)), 409
    channel_id = channel.get("id", "default")
    ch_keys = resolve_channel_keys(channel)

    provider = request.form.get("provider", PROVIDER_NANOBANANA)
    if provider not in VALID_PROVIDERS:
        provider = PROVIDER_NANOBANANA
    defaults = channel.get("defaults", {}) or {}
    openai_model = resolve_openai_image_model(request.form.get("openai_model"), defaults.get("openai_image_model"))
    openai_quality = _initial_openai_quality(openai_model, defaults, request.form.get("openai_quality"))
    gemini_opts = gemini_options(request.form.get("gemini_thinking_level"), request.form.get("gemini_image_size"))
    skip_decorative = request.form.get("skip_decorative", "off") == "on"
    style_preset = defaults.get("style_preset", "flat_infographic")
    if style_preset not in VALID_STYLES:
        style_preset = "flat_infographic"
    route_mode = request.form.get("route_mode", "auto")
    if route_mode not in ("auto", "all_ai"):
        route_mode = "auto"
    # 世界観統一モード（チェックON時のみ description を有効化）
    worldview_on = request.form.get("worldview_mode", "off") == "on"
    worldview_desc = request.form.get("worldview_desc", "").strip() if worldview_on else ""
    # ON なのに本文が空（フォーム未入力など）なら、チャンネル既定の世界観へフォールバック。
    # これで「先生キャラ等の設定が空欄で効かない」事故を防ぐ。
    if worldview_on and not worldview_desc:
        worldview_desc = defaults.get("worldview_desc", "").strip()
    # Named TV looks are a saved choice. Content instructions remain editable,
    # but a stale form must not silently drop the reference or substitute another look.
    if channel_id == "otona" and defaults.get("style_id"):
        worldview_on = True
        worldview_desc = defaults["worldview_desc"]
    elif defaults.get("style_id"):
        # 案件で選んだテイスト（2026-12-09 ロシアの「図解スタジオと同じ絵」／「これまでの素材スタジオ」）は
        # 画面の世界観の欄を使わず、保存した設定どおりにする（画面ではテイストを選ぶと世界観の欄が止まる）。
        worldview_on = bool(defaults.get("worldview_mode")) and bool((defaults.get("worldview_desc") or "").strip())
        worldview_desc = defaults["worldview_desc"].strip() if worldview_on else ""
    # キャラ固定の参照画像（チャンネル設定 character_ref）。存在すれば絶対パスを渡す。
    # 世界観モードON のときだけ有効（キャラ統一の一部）。
    character_ref_path = ""
    if worldview_on:
        _cref = defaults.get("character_ref", "").strip()
        if _cref:
            _crp = PROJECT_ROOT / _cref
            if _crp.exists():
                character_ref_path = str(_crp)
    if is_suasi_style(worldview_desc) and not character_ref_path:
        return jsonify(error="すあし社長の承認済み参照画像が見つかりません"), 400
    verify_diagrams = request.form.get("verify_diagrams", "off") == "on"
    try:
        web_image_count = int(request.form.get("web_image_count", "0"))
    except ValueError:
        web_image_count = 0
    web_image_count = max(0, min(web_image_count, 200))
    auto_web_photos = channel_id != "roshia" or (
        request.form.get("auto_web_photos") == "on" and web_image_count > 0)
    if not auto_web_photos:
        web_image_count = 0
    try:
        max_diagrams = int(request.form.get("max_diagrams", "150"))
    except ValueError:
        max_diagrams = 150
    max_diagrams = max(1, min(max_diagrams, 300))

    engine_settings = channel_diagrams.overrides(options)  # ロシアの標準の図解だけ。ほかは空
    if diagram:
        # Use the saved channel configuration even if the browser still has older controls.
        look = dict(defaults, **engine_settings)
        provider = look["provider"]
        openai_model = resolve_openai_image_model(look.get("openai_image_model"))
        openai_quality = _initial_openai_quality(openai_model, look)
        gemini_opts = gemini_options()
        style_preset = engine_settings.get("style_preset", style_preset)
        worldview_on = bool(look.get("worldview_mode"))
        worldview_desc = look.get("worldview_desc", "") if worldview_on else ""
        reference = look.get("character_ref")
        character_ref_path = str(PROJECT_ROOT / reference) if worldview_on and reference else ""
        route_mode, max_diagrams = "auto", options["target_count"]
        web_image_count, auto_web_photos = 0, False
        skip_decorative = bool(look.get("skip_decorative"))
        # No automatic paid redraws in diagram mode.
        verify_diagrams = False

    # API キー確認（チャンネルのキー＝個別 or 共通フォールバック）
    # ※タイプ別プロバイダ（例: 図解だけ gpt-image）はここでは必須にしない。
    #   キーが無い場合は _effective_type_providers が主プロバイダに自動代替し、ジョブを止めない。
    missing = []
    pass  # Subscription CLI does not require an Anthropic API key.
    if provider == PROVIDER_NANOBANANA and not ch_keys["gemini"]:
        missing.append("GEMINI_API_KEY")
    if provider == PROVIDER_GPT_IMAGE and not ch_keys["openai"]:
        missing.append("OPENAI_API_KEY")
    if missing:
        pfx = channel.get("api_env_prefix", "")
        hint = (f"（チャンネル「{channel.get('name','')}」用に {pfx}_... を設定）" if channel.get("dedicated_keys_only")
                else f"（チャンネル「{channel.get('name','')}」用に {pfx}_... を設定するか共通キーを設定）") if pfx else ""
        return jsonify({"error": f"{', '.join(missing)} が設定されていません{hint}"}), 400

    # 原稿取得（.docx は見出しを章として解析 / .json または貼り付けJSONは原稿パイプライン final.json 直結）
    from utils import parse_final_json, extract_from_final_json
    manuscript_text = ""
    prebuilt_chapters = None
    title_override = ""      # v3 Step7: final.json の tentative_title をタイトルに
    fact_context = ""        # v3 Step7: final.json の fact_report 等を chart 抽出の文脈に
    _final_obj = None
    if "manuscript_file" in request.files and request.files["manuscript_file"].filename:
        f = request.files["manuscript_file"]
        fname = f.filename.lower()
        raw = f.read()
        if fname.endswith(".docx"):
            try:
                from splitter import parse_docx_to_chapters
                manuscript_text, prebuilt_chapters = parse_docx_to_chapters(raw)
                if not prebuilt_chapters:
                    return jsonify({"error": ".docx から本文を抽出できませんでした"}), 400
            except Exception as e:
                logging.warning("A .docx could not be read: %s", type(e).__name__)
                return jsonify({"error": "この .docx を開けませんでした。Word で開けるかを確かめて保存し直すか、本文を貼り付けてください。"}), 400
        else:
            decoded = decode_text(raw)
            if decoded is None:
                return jsonify({"error": "原稿ファイルの文字を読み取れませんでした。UTF-8 の .txt か .docx で保存し直すか、本文を貼り付けてください。"}), 400
            _final_obj = parse_final_json(decoded)
            if fname.endswith(".json") and _final_obj is None:
                return jsonify({"error": "final.json の形式が不正です（本文の final キーが見つかりません）"}), 400
            if _final_obj is None:
                manuscript_text = decoded
    elif request.form.get("manuscript_text"):
        pasted = request.form["manuscript_text"]
        _final_obj = parse_final_json(pasted)  # JSON を貼り付けても final.json として扱う
        if _final_obj is None:
            manuscript_text = pasted
    else:
        return jsonify({"error": "原稿が入力されていません"}), 400

    # final.json から本文・タイトル・検証文脈を取り出す（存在しないキーは任意扱い）
    if _final_obj is not None:
        _info = extract_from_final_json(_final_obj)
        manuscript_text = _info["manuscript"]
        title_override = _info["title"]
        fact_context = _info["fact_context"]

    if len(manuscript_text.strip()) < 100:
        return jsonify({"error": "原稿が短すぎます（100文字以上必要）"}), 400

    try:
        concurrency = int(request.form.get("concurrency", "4"))
    except ValueError:
        concurrency = 4
    concurrency = max(1, min(concurrency, 8))

    user_instructions = request.form.get("user_instructions", "").strip()
    if diagram:
        concurrency = max(1, min(int(defaults.get("concurrency", 2)), 4))
        user_instructions = look.get("user_instructions", "").strip()
        if not material_project:
            trial = bool(options.get("trial"))
            card = "" if trial else request.form.get("card", "")  # 試しの回は、スタッフのカードに結び付けない
            title = request.form.get("title", "").strip() or title_override
            try:
                material_project = material_store.create_project(
                    OUTPUT_ROOT, options["channel"], title or manuscript_text.strip().splitlines()[0][:52], defaults,
                    "https://trello.com/c/" + card if card else "",
                    untitled=not title and channel_diagrams.by_engine({"diagram_options": options}), trial=trial)
                if material_project["profile"] != dict(defaults, coverage_mode="scene"):
                    return jsonify(error="案件の設定が更新されました。画面を再読み込みしてください。"), 409
            except ValueError as exc:
                return jsonify(error=str(exc)), 409
    elif not user_instructions:
        user_instructions = (channel.get("defaults", {}) or {}).get("user_instructions", "").strip()
    # この回の画像の指示（原稿入力の「画像の指示」・2026-12-09 図解スタジオと同じ）。チャンネル・案件の品質指示を
    # 消さずに先頭へ置き、優先させる。1枚の作り直しの指示は先頭1,000字を使うので、先頭なら必ず残る。
    extra_instructions = request.form.get("extra_instructions", "")
    if channel_diagrams.by_engine({"diagram_options": diagram and options}):  # 図解スタジオと同じく、書いたとおりに渡す
        extra_instructions = extra_instructions.strip()
        written = len(extra_instructions.replace("\r\n", "\n"))  # 送られてくる改行は2文字。画面での見た目どおりに数える
        if written > channel_diagrams.ENGINE_HINT_MAX:
            return jsonify(error=f"「今回の画像の指示」は{channel_diagrams.ENGINE_HINT_MAX:,}字までです（いま{written:,}字）。"), 400
    else:
        extra_instructions = _combine_extra_instructions(extra_instructions, "")
    user_instructions = extra_instructions if user_instructions == "" else _combine_extra_instructions(extra_instructions, user_instructions)

    job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(3)
    job_dir = OUTPUT_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    if material_project:
        try:
            context = material_store.bind_job(OUTPUT_ROOT, job_dir, material_project)
        except ValueError:  # 開始を押した瞬間に、ほかの人がこの案件を削除した
            shutil.rmtree(job_dir, ignore_errors=True)
            return jsonify(error="この案件は削除されました。原稿を控えてから、制作履歴の「新しく作る」で作り直してください。"), 409
        context["generation_settings"] = dict(
            engine_settings, provider=provider, openai_image_model=openai_model, openai_quality=openai_quality,
            style_preset=style_preset, worldview_desc=worldview_desc, worldview_mode=worldview_on,
            style_lock=bool(defaults.get("style_lock")) and bool(worldview_desc),
            character_ref=defaults.get("character_ref", "") if worldview_on else "",
            route_mode=route_mode, max_diagrams=max_diagrams, user_instructions=user_instructions,
            auto_web_photos=auto_web_photos, web_image_count=web_image_count,
            extra_instructions=extra_instructions)
        if diagram:
            context["generation_settings"]["diagram_options"] = options
        material_store.save(job_dir / "material_context.json", context)
        title_override = material_project["title"]
    (job_dir / "manuscript.txt").write_text(manuscript_text, encoding="utf-8")
    if user_instructions:
        (job_dir / "user_instructions.txt").write_text(user_instructions, encoding="utf-8")
    # .docx の見出しから作った章構造を保存（pipeline が読み込む）
    if prebuilt_chapters:
        material_store.save(job_dir / "prebuilt_chapters.json", {"chapters": prebuilt_chapters}, indent=None)

    # 冒頭・終わりの固定画像（任意）を保存（images/intro.*, images/outro.*）
    (job_dir / "images").mkdir(parents=True, exist_ok=True)
    for slot in ("intro", "outro"):
        f = request.files.get(f"{slot}_image")
        if f and f.filename:
            ext = os.path.splitext(f.filename)[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".webp"):
                from image_files import new_version
                with new_version(job_dir / "images" / f"{slot}{ext}") as tmp:
                    f.save(str(tmp))

    _set_job_state(
        job_id,
        status="queued",
        phase=0,
        message="キューに追加しました",
        percent=0,
        channel_id=channel_id,
        concurrency=concurrency,
        provider=provider,
        openai_quality=openai_quality,
        openai_model=openai_model,
        gemini_thinking_level=gemini_opts.get("gemini_thinking_level", ""),
        gemini_image_size=gemini_opts.get("gemini_image_size", ""),
        skip_decorative=skip_decorative,
        style_preset=style_preset,
        web_image_count=web_image_count,
        auto_web_photos=auto_web_photos,
        max_diagrams=max_diagrams,
        # 途中再開用に全パラメータを保存（サーバー再起動でメモリが消えても復元できる）
        route_mode=route_mode,
        worldview_desc=worldview_desc,
        style_lock=bool(defaults.get("style_lock", False)) and bool(worldview_desc),
        verify_diagrams=verify_diagrams,
        title_override=title_override,
        fact_context=fact_context,
        creator=(request.form.get("creator") or "").strip()[:20],
        **({"diagram_options": options} if diagram else {}),
        **({"start_key": start_key} if start_key else {}),
    )

    try:
        threading.Thread(
            target=_run_pipeline_thread,
            args=(job_id, manuscript_text, user_instructions, concurrency, provider, openai_quality,
                  skip_decorative, style_preset, web_image_count, max_diagrams, route_mode, worldview_desc, verify_diagrams,
                  channel_id, ch_keys, character_ref_path, title_override, fact_context),
            kwargs={"openai_model": openai_model,
                    "profile_override": material_project["profile"] if material_project else None},
            daemon=True,
        ).start()
    except RuntimeError:
        message = "原稿と設定を保存しました。生成を開始できなかったため、進捗画面から再開してください。"
        _set_job_state(job_id, status="interrupted", message=message)
        return jsonify(error=message, job_id=job_id, redirect=url_for("progress_page", job_id=job_id)), 503
    return jsonify({"job_id": job_id, "redirect": f"/progress/{job_id}"})


def _build_resume_args(job_id: str):
    """途中で止まったジョブの再開引数を、ディスク上の保存情報から復元する。

    戻り値: (args_tuple, error_message)。error_message が None なら再開可能。
    旧ジョブ（パラメータ未保存）はチャンネル既定値で補完する。
    """
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return None, "ジョブのデータがサーバー上にありません（再デプロイ等で消えた可能性）"
    if (job_dir / "manifest.json").exists() and not _get_job_state(job_id).get("ai_missing"):
        return None, "このジョブは完了済みです（再開は不要）"
    manuscript_path = job_dir / "manuscript.txt"
    if not manuscript_path.exists():
        return None, "原稿ファイルが見つからないため再開できません（新規ジョブとして作り直してください）"
    try:
        manuscript_text = manuscript_path.read_text(encoding="utf-8")
    except Exception:
        return None, "原稿ファイルを読み込めませんでした"
    if len(manuscript_text.strip()) < 100:
        return None, "保存された原稿が短すぎるため再開できません"

    job_state = load_json(job_dir / "job.json", {})
    channel = get_channel(job_state.get("channel_id", "default"))
    channel_id = channel.get("id", "default")
    defaults = _job_defaults(job_dir, channel)
    ch_keys = resolve_channel_keys(channel)

    user_instructions = ""
    ui_path = job_dir / "user_instructions.txt"
    if ui_path.exists():
        try:
            user_instructions = ui_path.read_text(encoding="utf-8")
        except Exception:
            pass

    def _int_of(key, fallback, lo, hi):
        try:
            v = int(job_state.get(key) if job_state.get(key) is not None else fallback)
        except (TypeError, ValueError):
            v = int(fallback)
        return max(lo, min(hi, v))

    provider = job_state.get("provider") or defaults.get("provider", PROVIDER_NANOBANANA)
    if provider not in VALID_PROVIDERS:
        provider = PROVIDER_NANOBANANA
    openai_quality = job_state.get("openai_quality") or defaults.get("openai_quality", "medium")
    if openai_quality not in ("low", "medium", "high"):
        openai_quality = "medium"
    style_preset = job_state.get("style_preset") or defaults.get("style_preset", "flat_infographic")
    if style_preset not in VALID_STYLES:
        style_preset = "flat_infographic"
    route_mode = job_state.get("route_mode") or defaults.get("route_mode", "auto")
    if route_mode not in ("auto", "all_ai"):
        route_mode = "auto"
    worldview_desc = job_state.get("worldview_desc")
    if worldview_desc is None:
        # 旧ジョブ: worldview 指定が保存されていない → チャンネル既定にフォールバック
        worldview_desc = defaults.get("worldview_desc", "") if defaults.get("worldview_mode", True) else ""
    verify_diagrams = job_state.get("verify_diagrams")
    if verify_diagrams is None:
        verify_diagrams = bool(defaults.get("verify_diagrams", False))
    skip_decorative = bool(job_state.get("skip_decorative", defaults.get("skip_decorative", False)))
    concurrency = _int_of("concurrency", defaults.get("concurrency", 4), 1, 24)
    web_image_count = _int_of("web_image_count", defaults.get("web_image_count", 0), 0, 200)
    max_diagrams = _int_of("max_diagrams", defaults.get("max_diagrams", 150), 1, 300)
    title_override = job_state.get("title_override") or ""
    fact_context = job_state.get("fact_context") or ""
    openai_model = resolve_openai_image_model(job_state.get("openai_model"), defaults.get("openai_image_model"))

    character_ref_path = ""
    _cref = (defaults.get("character_ref") or "").strip()
    if worldview_desc and _cref:
        _crp = PROJECT_ROOT / _cref
        if _crp.exists():
            character_ref_path = str(_crp)
    if is_suasi_style(worldview_desc) and not character_ref_path:
        return None, "すあし社長の承認済み参照画像が見つかりません"
    if job_state.get("diagram_options"):
        message = channel_diagrams.unavailable(sys.modules[__name__], channel, defaults)
        if message:
            return None, message

    args = (job_id, manuscript_text, user_instructions, concurrency, provider, openai_quality,
            skip_decorative, style_preset, web_image_count, max_diagrams, route_mode,
            worldview_desc, bool(verify_diagrams), channel_id, ch_keys, character_ref_path,
            title_override, fact_context, True, openai_model)  # resume=True
    return args, None


_STOPPED = frozenset({"error", "failed", "interrupted", "cancelled"})


def _resume_job(job_id: str, note: str, only=_STOPPED, *, automatic_source=None, **extra):
    """止まった回の続きを始める。戻り値は (エラー文, HTTP の状態)。始められたら (None, 200)。

    画面の「残りの生成を再開」と、再起動の後の自動の再開（restart_followup.py）が同じ道を通る。
    extra は回の状態に一緒に残す（自動で始めた印など）。
    """
    with _RESUME_LOCK:
        state = _get_job_state(job_id)
        with _QUEUE_LOCK:
            active = job_id == _RUNNING["job_id"] or job_id in _QUEUE
        if active or state.get("status") not in only:
            return "実行中・待機中・完了済み、または状態未確認のため再開できません。画面を更新してください", 409
        if automatic_source is not None:
            import restart_followup
            if state.get("cancel_requested_at") or not restart_followup.same_interruption(state, automatic_source):
                return "再開の準備中に作業の状態が変わりました", 409
            if why := restart_followup.may_resume(sys.modules[__name__], state):
                return why, 409
        if production_history.retired(OUTPUT_DIR / job_id):  # 押した要求が待つ間に、公開から30日の片付けが終わった
            return "公開後の画像整理を開始した案件です。設定・指示の履歴を開いてください。", 410
        if _REDRAWING[job_id] > 0:
            return "この回の画像を1枚作り直している途中です。終わってから、もう一度押してください", 409
        if material_store.storage_status(OUTPUT_ROOT)["level"] in ("full", "unknown"):
            return material_store.CAPACITY_ERROR["error"], 507
        try:
            args, err = _build_resume_args(job_id)
        except Exception as exc:
            logging.warning("Could not rebuild the settings of a stopped job: %s", type(exc).__name__)
            err = "この回の記録を読めないため、再開できません。管理者に知らせてください"
        if err:
            return err, 400
        only_missing = state.get("status") == "completed"  # 完成した回の、描けなかった絵だけを描く
        if only_missing:
            extra["ai_missing"] = 0
        # 前に「止める」を押した印も消す。残すと、順番待ちの間に再起動した時に「止めた回」と取り違える
        _set_job_state(job_id, status="queued", phase=0, message="再開の準備中...", percent=0, cancel_requested_at="", **extra)
        _add_log(job_id, "system", note)
        try:
            if only_missing:
                # 前の完成の記録は控えに回し、止まった回の続きと同じ道を通す（計画は残っているので、設計は変わらない）。
                # 状態より後に動かす。間で落ちても、完成の記録がまだあるので、起動した時に完成した回へ戻る
                import russia_diagram
                done = OUTPUT_DIR / job_id / "manifest.json"
                if done.exists():
                    os.replace(done, done.with_name(russia_diagram.BEFORE))
            threading.Thread(target=_run_pipeline_thread, args=args, daemon=True).start()
        except Exception:
            from job_recovery import finished_state
            kept = finished_state(OUTPUT_DIR / job_id)  # 控えに回せなかった時は、完成の記録がそのまま残っている
            if kept:
                _set_job_state(job_id, **kept)
            elif not _back_to_finished(job_id, "残りの絵を描き始められませんでした。"):
                _set_job_state(job_id, status="interrupted", message="再開を開始できませんでした。保存済みの素材は保持しています")
            return "再開を開始できませんでした。画面を更新してください", 503
    return None, 200


@app.route("/api/resume/<job_id>", methods=["POST"])
@login_required
def api_resume(job_id):
    """途中で止まったジョブを再開する（完了済みの成果物はスキップして残りだけ実行）。

    図解スタジオと同じ作り方の回は、完了した後も、描けなかった絵だけを同じ設計で描ける。
    """
    # 人が再開した回は、もう一度再起動で止まっても、また1度だけ自動で続きを始める
    only = _STOPPED | ({"completed"} if _get_job_state(job_id).get("ai_missing") else set())
    err, code = _resume_job(job_id, "再開リクエストを受け付けました（完了済みの成果物は再利用します）", only, auto_resumed_at="")
    if err:
        return jsonify({"error": err}), code
    return jsonify({"ok": True, "job_id": job_id, "redirect": f"/progress/{job_id}"})


_CANDIDATE_SECONDS = 20


@app.route("/api/web_candidates/<job_id>/<int:no>")
@login_required
def api_web_candidates(job_id, no):
    """その文のWeb検索候補ページから、差し替え可能な画像候補（最大4件）を解決して返す。

    候補ページURLは生成時に保存済み（web_candidates）。ここで初めて各ページの
    主画像（Wikipedia APIサムネ / og:image）を解決する＝選ぶ時だけコストを払う。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as _FutTimeout
    from web_searcher import _wikipedia_image_url, _page_main_image
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return jsonify({"error": "ジョブが見つかりません"}), 404
    snap = load_json(job_dir / "rows_progress.json", {"rows": []})
    row = next((r for r in snap.get("rows", []) if r.get("no") == no), None)
    cands = (row or {}).get("web_candidates") or []
    if not cands:
        return jsonify({"items": [], "current": ""})

    def _resolve(c):
        u = c.get("url", "")
        img = _wikipedia_image_url(u) if "wikipedia.org/wiki/" in u else _page_main_image(u)
        return {"page_url": u, "title": c.get("title", ""), "image_url": img}

    items = []
    ex = ThreadPoolExecutor(max_workers=4)
    try:
        for f in as_completed([ex.submit(_resolve, c) for c in cands[:4]], timeout=_CANDIDATE_SECONDS):
            try:
                it = f.result()
            except Exception:
                continue
            if it.get("image_url"):
                items.append(it)
    except _FutTimeout:
        pass  # 解決できた分だけ返す
    finally:
        # with で囲むと残りの検索が終わるまで待ち、20秒の上限が守られなかった（2026-12-23）
        ex.shutdown(wait=False, cancel_futures=True)
    order = {c.get("url", ""): i for i, c in enumerate(cands)}
    items.sort(key=lambda it: order.get(it["page_url"], 99))
    return jsonify({"items": items, "current": (row or {}).get("web_source_url", "")})


@app.route("/api/web_pick/<job_id>/<int:no>", methods=["POST"])
@login_required
@_one_picture
def api_web_pick(job_id, no):
    """候補から選んだWeb写真をその文の画像として採用する（DL→差し替え→出典更新）。"""
    from row_generation import NO_PHOTO, by_hand
    from web_searcher import download_thumbnail, _wikipedia_image_url, _page_main_image
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return jsonify({"error": "ジョブが見つかりません"}), 404
    page_url = (request.form.get("page_url") or "").strip()
    image_url = (request.form.get("image_url") or "").strip()
    title = (request.form.get("title") or "").strip()
    if not page_url:
        return jsonify({"error": "候補ページが指定されていません"}), 400
    if not image_url:
        image_url = (_wikipedia_image_url(page_url) if "wikipedia.org/wiki/" in page_url
                     else _page_main_image(page_url))
    if not image_url:
        return jsonify({"error": "このページから画像を取得できませんでした"}), 422
    fname = f"{no}.jpg"
    _preserve_before_regen(job_dir, no)
    if not download_thumbnail(image_url, job_dir / "images" / fname):
        return jsonify({"error": "画像のダウンロードに失敗しました"}), 502
    # 前の写真のライセンス・作者を、選び直した写真に付けない。種類も「Web写真」にそろえる（続きを作っても AI の絵に戻らない）
    _update_regen_snapshot(job_dir, no, True, filename=fname, engine="web", route="web_photo",
                           route_reason="候補から選んだWeb写真", extra=by_hand(None, web_fallback=False, **{
                               **NO_PHOTO, "web_source_url": page_url, "web_source_title": title, "web_thumb_url": image_url,
                               "web_local_file": fname, "web_picked": True}))
    return jsonify({"ok": True, "no": no, "filename": fname,
                    "source_url": page_url,
                    "ts": datetime.now().strftime("%H%M%S")})


@app.route("/progress/<job_id>")
@login_required
def progress_page(job_id):
    from material_review import google_client_id
    d = _safe_job_dir(job_id)
    state = load_json(d / "job.json", {}) if d else {}
    manifest = load_json(d / "manifest.json", {}) if d else {}
    channel_id = (state or {}).get("channel_id") or (manifest or {}).get("channel_id")
    if not session.get("material_csrf"):
        session["material_csrf"] = secrets.token_urlsafe(32)
    here = channel_diagrams.switched(sys.modules[__name__])
    return render_template("progress.html", job_id=job_id, material_csrf=session["material_csrf"],
                           diagram_mode=bool((state or {}).get("diagram_options") or (manifest or {}).get("diagram_options")),
                           by_zukai=channel_diagrams.by_engine(state) or channel_diagrams.by_engine(manifest),
                           # 図解スタジオと同じ作り方の回だけ：この回の原稿と設定で、新しい回を作る入口
                           again_href=("/materials/diagram?channel=russia" + ("" if here else "&here=1") + "&from=" + job_id
                                       if channel_diagrams.by_engine(state) and (here or channel_diagrams.trial(state)) else ""),
                           google_sheets_client_id=google_client_id(),
                           material_supported=channel_id in material_store.ALIASES,
                           material_channel=material_store.ALIASES.get(channel_id, ""))


@app.route("/api/status/<job_id>")
@login_required
def api_status(job_id):
    state = _get_job_state(job_id)
    if not state:
        return jsonify({"status": "not_found"}), 404
    from image_memory import effective_concurrency
    response = dict(state)
    if "message" in response:
        response["message"] = channel_access.plain(response["message"])
    if state.get("concurrency"):
        response["effective_concurrency"] = effective_concurrency(state["concurrency"], state.get("provider", "gpt-image"))
    if state.get("status") == "interrupted":
        import restart_followup
        response["resuming_soon"] = restart_followup.coming_soon(sys.modules[__name__], state)
    if state.get("status") == "completed" and state.get("ai_missing"):
        import russia_diagram
        left = russia_diagram.left_to_draw(OUTPUT_DIR / job_id)  # 素材選びで作り直した場面は、もう一度描かせない
        response["ai_missing"] = state["ai_missing"] if left is None else left
    return jsonify(response)


@app.route("/api/rows/<job_id>")
@login_required
def api_rows(job_id):
    """センテンス行の進捗。変わっていなければ 304（画面は数秒ごとに読む。241文の回で1回が数百KBになる）。"""
    path = OUTPUT_DIR / job_id / "rows_progress.json"
    try:
        stat = path.stat()
        etag = f"r2-{stat.st_mtime_ns:x}-{stat.st_size:x}"  # r2：失敗の理由を言い換えて返す形
    except OSError:
        etag = "none"
    if request.if_none_match.contains_weak(etag):
        response = Response(status=304)
    else:
        saved = load_json(path, {"rows": []})
        response = jsonify({**saved, "rows": [image_errors.shown_row(row) for row in saved.get("rows", [])]})
    response.set_etag(etag, weak=True)
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@app.route("/api/logs/<job_id>")
@login_required
def api_logs(job_id):
    since = max(0, request.args.get("since", 0, type=int))
    with _jobs_lock:
        logs = list(_job_logs.get(job_id, []))
    if not logs:
        logs = load_json(OUTPUT_DIR / job_id / "logs.json", [])
    return jsonify({"logs": logs[since:], "total": len(logs)})


@app.route("/api/manifest/<job_id>")
@login_required
def api_manifest(job_id):
    manifest = load_json(OUTPUT_DIR / job_id / "manifest.json", {})
    return jsonify(manifest)


# ===== 版を比べる（2026-09-25 社長「実際にどういうイラストが出たか比較してみたい」）=====
# 同じ原稿を別の設定・モデルで作ったジョブを、文ごとに横へ並べる読み取り専用の画面。
_COMPARE_MAX_JOBS = 4
_COMPARE_TYPE_LABELS = {
    "illustration": "イラスト", "diagram": "図解", "chart": "グラフ", "realphoto": "実写風AI",
    "web_photo": "Web写真", "map": "地図", "decorative": "装飾", "skip": "なし",
}


def _compare_norm(text: str) -> str:
    """文の突き合わせ用に、空白と全角/半角の記号の違いを消す。"""
    table = str.maketrans({"？": "?", "！": "!", "，": ",", "．": "."})
    return "".join((text or "").translate(table).split())


def _compare_job_label(manifest: dict, state: dict) -> str:
    """列の見出し: 画像モデルと世界観ロックの有無（作った時点の設定）。"""
    src = manifest or state or {}
    provider = src.get("provider") or ""
    model = src.get("openai_model") or ""  # 古いジョブは型番を残していない（推測で書かない）
    tp = src.get("type_providers") or {}
    if provider == "gpt-image":
        engines = f"すべて {model or 'gpt-image'}"
    elif tp.get("diagram") == "gpt-image":
        engines = f"イラスト Gemini／図解 {model or 'gpt-image'}"
    else:
        engines = "Gemini（nanobanana）" if provider == "nanobanana" else provider
    _gemini_label = gemini_options_label(src.get("gemini_thinking_level"), src.get("gemini_image_size"))
    if _gemini_label and provider != "gpt-image":
        engines += f"（{_gemini_label}）"
    if "style_lock" not in src:
        lock = "旧設定（世界観ロック前）"
    else:
        lock = "世界観ロック" if src.get("style_lock") else "ロックなし"
    return f"{engines}｜{lock}"


def _compare_cell(job_id: str, row: dict) -> dict:
    local = row.get("web_local_file") or ""
    filename = row.get("filename") or ""
    src = thumb = ""
    if local or filename:
        name = local or filename
        src = f"/results/{job_id}/images/{name}"
        thumb = f"/thumb/{job_id}/{name}"  # 一覧は縮小版（原寸は1枚1MB超で78枚並ぶと重い）
    elif row.get("web_thumb_url"):
        src = thumb = row.get("web_thumb_url")
    route = row.get("route") or row.get("type") or ""
    return {
        "no": row.get("no"),
        "src": src,
        "thumb": thumb,
        "type": _COMPARE_TYPE_LABELS.get(route, route),
        "status": row.get("status") or "",
        "issue": (row.get("verify_reason") or "") if row.get("verify_issue") else "",
        "style_fixed": bool(row.get("style_fixed")),
    }


def _compare_table(jobs: list) -> list:
    """1列目のジョブの文の順に、他のジョブの同じ文（または含み合う文）を並べる。"""
    if not jobs:
        return []
    table = []
    others = [{_compare_norm(r.get("sentence", "")): r for r in j["rows"]} for j in jobs[1:]]
    for base in jobs[0]["rows"]:
        key = _compare_norm(base.get("sentence", ""))
        if not key:
            continue
        cells = [_compare_cell(jobs[0]["id"], base)]
        for job, by_text in zip(jobs[1:], others):
            match = by_text.get(key)
            if match is None:  # 分け方が違う文（2文が1文になった等）は含み合う文を探す
                match = next((r for k, r in by_text.items() if k and (key in k or k in key)), None)
            cells.append(_compare_cell(job["id"], match) if match else None)
        table.append({"sentence": base.get("sentence", ""), "cells": cells})
    return table


_THUMB_WIDTH = 480
_THUMB_SLOT = threading.BoundedSemaphore(1)  # 比べる画面は一度に何十枚も頼む。原寸を同時に開くとメモリが足りなくなる


@app.route("/thumb/<job_id>/<path:filename>")
@login_required
def serve_thumb(job_id, filename):
    """一覧用の縮小画像（幅480pxのJPEG）。初回に作ってジョブの thumbs/ に置き、元画像が
    作り直されたら作り直す。images/ の外なので ZIP や一覧の画像には混ざらない。"""
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return "結果が見つかりません", 404
    images_dir = contained_path(job_dir, "images")
    if images_dir is None:
        return "画像が見つかりません", 404
    images_dir = images_dir.resolve()
    src = (images_dir / filename).resolve()
    try:
        src.relative_to(images_dir)
    except ValueError:
        return "不正なパスです", 400
    if not src.is_file() or src.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        return "画像が見つかりません", 404
    thumbs = contained_path(job_dir, "thumbs")
    if thumbs is None:
        return "画像が見つかりません", 404
    thumbs.mkdir(parents=True, exist_ok=True)
    dst = contained_path(thumbs, f"{src.stem}_{src.suffix.lstrip('.').lower()}_w{_THUMB_WIDTH}.jpg")
    if dst is None:
        return "画像が見つかりません", 404
    try:
        if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
            from PIL import Image
            with _THUMB_SLOT, open_image(src) as im:
                im = im.convert("RGB")
                im.thumbnail((_THUMB_WIDTH, _THUMB_WIDTH))
                tmp = dst.with_suffix(".tmp")
                im.save(tmp, format="JPEG", quality=82)
            tmp.replace(dst)
    except Exception:
        return send_from_directory(str(images_dir), src.name)  # 縮小に失敗しても原寸で見せる
    response = send_file(str(dst), mimetype="image/jpeg", max_age=300)
    response.cache_control.public, response.cache_control.private = None, True  # 途中の Cloudflare に控えさせない（見てよい人を毎回確かめる）
    return response


@app.route("/compare")
@login_required
def compare_jobs():
    """同じ原稿の別の版（設定・モデル違い）を、文ごとに横並びで比べる（読み取りのみ）。"""
    ids = []
    for raw in (request.args.get("jobs") or "").split(","):
        jid = raw.strip()
        if jid and jid not in ids and _safe_job_dir(jid) and not production_history.retired(OUTPUT_DIR / jid):
            ids.append(jid)
    jobs = []
    for jid in ids[:_COMPARE_MAX_JOBS]:
        job_dir = _safe_job_dir(jid)
        if not job_dir or not job_dir.exists():
            continue
        manifest = load_json(job_dir / "manifest.json", {})
        state = load_json(job_dir / "job.json", {})
        rows = manifest.get("rows") or load_json(job_dir / "rows_progress.json", {"rows": []}).get("rows", [])
        jobs.append({
            "id": jid,
            "title": manifest.get("title") or state.get("title") or jid,
            "status": state.get("status", ""),
            "label": _compare_job_label(manifest, state),
            "rows": rows,
        })
    recent = []
    if OUTPUT_DIR.exists():
        for d in sorted(OUTPUT_DIR.iterdir(), reverse=True):
            if len(recent) >= 30:
                break
            if not d.is_dir() or d.name.startswith("scene_fix_") or production_history.retired(d):
                continue
            m = load_json(d / "manifest.json", {})
            s = load_json(d / "job.json", {})
            if (not m and not s or channel_diagrams.trial(s) or channel_diagrams.trial(m)
                    or not channel_access.may_job(sys.modules[__name__], d.name)):
                continue
            recent.append({"id": d.name, "title": m.get("title") or s.get("title") or d.name,
                           "channel": m.get("channel_id") or s.get("channel_id") or ""})
    table = _compare_table(jobs)
    # 既定では2つ以上の版にある文だけを出す（長い本番の回と短い試験を並べた時に空欄だらけにしない）
    show_all = request.args.get("all") == "1"
    hidden = 0
    if len(jobs) >= 2 and not show_all:
        shared = [row for row in table if sum(c is not None for c in row["cells"]) >= 2]
        hidden = len(table) - len(shared)
        table = shared
    return render_template("compare.html", jobs=jobs, table=table, hidden=hidden, show_all=show_all,
                           recent=recent, selected=ids, max_jobs=_COMPARE_MAX_JOBS)


@app.route("/api/jobs/<job_id>/cancel", methods=["POST"])
@login_required
def api_cancel_job(job_id):
    """生成中・順番待ちの回を止める（作り終えた素材は残す・2026-10-22 の見直し）。"""
    import job_control
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return jsonify({"ok": False, "error": "ジョブが見つかりません"}), 404
    if not _job_busy(job_id):
        return jsonify({"ok": False, "error": "この回は生成中・順番待ちではありません。画面を再読み込みしてください。"}), 409
    job_control.request(job_dir)
    if not _job_busy(job_id):
        # 押した瞬間に作り終えた。合図を残すと、この後の1枚の作り直しまで「中止しました」になる
        job_control.clear(job_dir)
        return jsonify({"ok": False, "error": "ちょうど作り終えたところでした。画面を再読み込みしてください。"}), 409
    _add_log(job_id, "system", "止める指示を受け付けました（作りかけの1枚が終わりしだい止まります）")
    _set_job_state(job_id, message="止めています… 作りかけの画像が終わりしだい止まります。",
                   cancel_requested_at=datetime.now().isoformat())
    return jsonify({"ok": True, "job_id": job_id})


def _work_in(job_dir) -> list:
    """消すと戻せない、人の作業（採用・編集への指示・コメント）。読めない時は、あるものとして扱う。"""
    from material_comments import counts
    if not (job_dir / "material_library.json").exists():
        return []
    try:
        library, comments = material_store.load_library(job_dir), counts(job_dir)
    except Exception:
        return ["読み取れない作業の記録"]
    found = {"採用した場面 {} 件": len(library["selections"]),
             "編集への指示 {} 件": len(library["edit_notes"]) + len(library["scene_edit_notes"]),
             "コメント {} 件": comments["open"] + comments["resolved"]}
    return [label.format(count) for label, count in found.items() if count]


@app.route("/api/jobs/<job_id>", methods=["DELETE", "POST"])
@login_required
def api_delete_job(job_id):
    """過去ジョブの出力一式を削除する。"""
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists() or not job_dir.is_dir():
        return jsonify({"ok": False, "error": "ジョブが見つかりません"}), 404
    if _job_busy(job_id):
        # 生成中・順番待ちの回を消すと、作っている人の回がその場で壊れる（2026-10-22 の見直し）
        return jsonify({"ok": False, "error": "この回は生成中か順番待ちのため削除できません。終わってから削除してください。"}), 409
    if any(key[0] == job_id for key in list(material_routes.ACTIVE)):
        return jsonify({"ok": False, "error": "この回の候補を作っている途中のため削除できません。終わってから削除してください。"}), 409
    if _being_redrawn(job_id):
        return jsonify({"ok": False, "error": "この回の画像を作り直している途中のため削除できません。終わってから削除してください。"}), 409
    kept = _work_in(job_dir)
    if kept and request.args.get("confirm") != "work":
        return jsonify({"ok": False, "needs_confirm": True, "error": "この回には、" + "・".join(kept) + "が残っています。"}), 409

    with _RESUME_LOCK:
        # 確かめている間に再開・作り直しが始まった回を、作っている途中で消さない（この鍵の中では、どちらも始められない）
        if _job_busy(job_id) or _REDRAWING[job_id] > 0:
            return jsonify({"ok": False, "error": "この回は動き始めたため削除できません。終わってから削除してください。"}), 409
        try:
            shutil.rmtree(job_dir)
        except Exception as e:
            return jsonify({"ok": False, "error": f"削除に失敗しました: {str(e)[:150]}"}), 500
        with _jobs_lock:
            _jobs.pop(job_id, None)
            _job_logs.pop(job_id, None)
    return jsonify({"ok": True, "job_id": job_id})


def _finish_cancelled_job(job_dir, job_id: str) -> None:
    """止めた回の後始末：作りかけの行を「中止」にし、状態を cancelled に（再開できる）。"""
    if _back_to_finished(job_id, "残りの絵は、途中で止めました。"):
        _add_log(job_id, "system", "利用者の操作で生成を止めました")
        return
    done = {}
    try:
        rows_path = job_dir / "rows_progress.json"
        snap = load_json(rows_path, {"rows": []})
        dirty = False
        for r in snap.get("rows", []):
            if r.get("status") in ("generating", "pending") and r.get("display") == "image":
                if r.get("filename") and (job_dir / "images" / r["filename"]).is_file():
                    r["status"] = "ok"  # 描き直しの途中で止めた絵。元の画像は残っている
                else:
                    r["status"] = "failed"
                    r["error"] = "中止しました"
                dirty = True
        if dirty:
            material_store.save(rows_path, snap, indent=None)
        done = {"generated": sum(r.get("status") == "ok" and bool(r.get("filename")) for r in snap.get("rows", [])),
                "total_sentences": len(snap.get("rows", []))}
    except Exception:
        pass
    _set_job_state(job_id, status="cancelled", message="途中で止めました。作り終えた素材は残っています。続きは「残りの生成を再開」から。", **done)
    _add_log(job_id, "system", "利用者の操作で生成を止めました")


def _job_busy(job_id: str) -> bool:
    """このプロセスで生成中・順番待ちの回か。

    ファイルの記録だけで「実行中」のまま残った壊れた回（前のプロセスの名残）は消せるよう、
    いま動いているこのプロセスの列と状態だけを見る。"""
    with _QUEUE_LOCK:
        if job_id in _QUEUE or _RUNNING.get("job_id") == job_id:
            return True
    with _jobs_lock:
        status = (_jobs.get(job_id) or {}).get("status")
    return bool(status) and status not in {"completed", "error", "failed", "cancelled", "interrupted"}


def _busy_reply():
    """生成中・順番待ちの回の1枚を直そうとした時の返事。

    生成中は、生成の本体が手元の記録で rows_progress.json を書き続ける。その間に1枚だけ作り直すと、
    絵は新しいのに記録は古いまま、または描き直した絵が後から上書きされる（2026-12-23）。
    """
    return jsonify({"error": "この回は生成中です。生成が終わってから、もう一度お試しください。"}), 409


def _preserve_before_regen(job_dir, no) -> None:
    """作り直しで上書きする前に、今の画像を採用画面の候補として残す（元に戻せるように・2026-10-22）。"""
    try:
        row = next((r for r in material_store.source_rows(job_dir) if str(r.get("no")) == str(no)), None)
        filename = (row or {}).get("filename") or (row or {}).get("web_local_file")
        if not filename:
            return
        path = material_store.safe_path(Path(job_dir) / "images", filename)
        if not path.is_file():
            return
        with material_store.LOCK:
            library = material_store.load_library(job_dir)
            before = len(library["candidates"].get(str(no), []))
            material_store.snapshot(job_dir, library, str(no), path, "作り直す前の素材",
                                    {k: row.get(k, "") for k in ("web_source_url", "license", "attribution", "route")})
            if len(library["candidates"].get(str(no), [])) > before:
                material_store.commit_library(job_dir, library, "sync", {"added": 1})
    except Exception as exc:
        print(f"  [regen] 作り直す前の画像を残せませんでした（作り直しは続けます）: {type(exc).__name__}", flush=True)


def _renew_simple_prompt(job_dir, target, params, defaults, ch_keys, style_lock_text, script=None) -> bool:
    """簡易の指示文の文を、もう一度 AI に頼む。できたら target と prompts.json を書き換えて True。"""
    from prompter import generate_all_prompts
    from utils import get_anthropic_client
    try:
        row = generate_all_prompts(
            get_anthropic_client(ch_keys.get("anthropic", "")), [dict(target)],
            title=params.get("title") or "センテンス図解",
            user_instructions=params.get("user_instructions") or defaults.get("user_instructions", "") or "",
            style_preset=params.get("style_preset", "flat_infographic"),
            worldview_desc=style_lock_text or params.get("worldview_desc") or defaults.get("worldview_desc", "") or "",
            max_workers=1, style_lock=bool(style_lock_text), script=script)[0]
    except Exception as exc:
        logging.warning("Could not renew a simple image prompt: %s", type(exc).__name__)
        return False
    if row.get("prompt_fallback") or not row.get("prompt"):
        return False  # まだ AI が答えない。今までの簡易の指示文で描く
    target.update(row, prompt_fallback=False)  # 保存は上書きなので、印は消さずに False で残す
    _save_regen_prompt(job_dir, target)
    return True


def _update_regen_snapshot(job_dir, no, ok, filename=None, engine=None, route=None, route_reason=None, status=None, extra=None):
    """再生成結果を rows_progress.json に反映（chart/map/AI 共通）。

    read-modify-write 全体を SNAPSHOT_IO_LOCK で直列化する。
    同時に2枚再生成した場合や、実行中ジョブの _dump_snapshot と重なった場合に
    片方の更新が失われる競合を防ぐ。
    """
    snap_path = job_dir / "rows_progress.json"
    with SNAPSHOT_IO_LOCK:
        snap = load_json(snap_path, {"rows": []})
        found = False
        for r in snap.get("rows", []):
            if r.get("no") == no:
                found = True
                r["status"] = status or ("ok" if ok else "failed")
                if filename:
                    r["filename"] = filename
                    if ok:
                        r.pop("prompt_fallback", None)  # 絵が替わった。簡易の指示で描いた時は extra で付け直す
                if engine:
                    r["engine"] = engine
                if route:
                    r["route"] = route
                if route_reason:
                    r["route_reason"] = route_reason
                if extra:
                    r.update(extra)
                break
        if not found:
            # 記録が一瞬読めなかった時に、空の記録で上書きしない（回の全部の場面が消える）
            logging.warning("Scene %s was not found in the progress record", no)
            return
        try:
            material_store.save(snap_path, snap, indent=None)
        except Exception as exc:
            logging.warning("Could not save the progress record: %s", type(exc).__name__)


def _mark_regen_failed(job_dir, no, message, route=None, route_reason=None):
    """再生成失敗を snapshot に残し、UI が生成中のまま固まらないようにする。"""
    _update_regen_snapshot(
        job_dir,
        no,
        False,
        route=route or None,
        route_reason=route_reason or "再生成失敗",
        status="failed",
        extra={
            "error": str(message or "再生成失敗")[:300],
            "regen_finished_at": datetime.now().isoformat(timespec="seconds"),
            "verify_issue": True,
        },
    )


def _find_existing_scene_image(job_dir, no, snap_row=None, target=None):
    """個別再生成の元画像を探す。見つからなければ None（従来の新規生成へ）。"""
    image_dir = job_dir / "images"
    candidates = []
    for row in (snap_row or {}, target or {}):
        fname = row.get("filename") or row.get("web_local_file")
        if fname:
            candidates.append(image_dir / Path(str(fname)).name)
    candidates.extend([
        image_dir / f"{no}.png",
        image_dir / f"{no}.jpg",
        image_dir / f"{no}.jpeg",
        image_dir / f"{no}.webp",
    ])
    for p in candidates:
        if p.is_file():
            from image_files import is_complete_image, archive_incomplete_image
            if is_complete_image(p):
                return p
            # Do not regenerate over an incomplete file if preserving it fails.
            archive_incomplete_image(p, job_dir)
    return None


def _save_regen_prompt(job_dir, row):
    """ルート変更再生成で作った prompt を prompts.json に保存して次回再生成でも使えるようにする。"""
    prompts_path = job_dir / "prompts.json"
    with SNAPSHOT_IO_LOCK:  # 2枚を並べて作り直しても、片方の指示文を消さない
        data = load_json(prompts_path)
        if not data and prompts_path.exists():
            logging.warning("Could not read the saved prompts")  # 読めない記録を、1枚分だけで上書きしない
            return
        data = data or {"rows": []}
        rows = data.get("rows", [])
        replaced = False
        for i, existing in enumerate(rows):
            if existing.get("no") == row.get("no"):
                merged = dict(existing)
                merged.update(row)
                rows[i] = merged
                replaced = True
                break
        if not replaced:
            rows.append(row)
        data["rows"] = rows
        try:
            material_store.save(prompts_path, data, indent=None)
        except Exception:
            pass


def _forced_route_user_instructions(force_route: str, base_instructions: str = "") -> str:
    """ルート変更再生成でも通常生成のチャンネル指示を維持し、必要な差分だけ足す。"""
    base = (base_instructions or "").strip()
    common = "Regenerate this item using the forced route/type. "
    if force_route == "realphoto":
        route_note = (
            common +
            "Create a photorealistic documentary-style image. "
            "Do not make an illustration, diagram, chart, graph, map, or icon layout. "
            "Do not add Japanese labels inside the image."
        )
    elif force_route == "illustration":
        route_note = (
            common +
            "Create a clear educational illustration. "
            "Do not make a chart, graph, map, or realistic photo."
        )
    elif force_route == "diagram":
        route_note = (
            common +
            "Create a simple, clear diagram. Do not make a chart, graph, map, realistic photo, "
            "or generic illustration. Keep the channel's normal visual style and quality rules."
        )
    else:
        route_note = common
    return f"{base}\n\n{route_note}".strip() if base else route_note


def _restyle_regenerated_chart(job_dir, no, ch_keys, defaults, manifest, job_state, sentence="", spec=None) -> dict:
    """グラフ1枚の作り直しでも、チャンネル設定が chart_ai_restyle なら「先生が紹介」の版も描く。

    戻り値は rows_progress.json に足す項目（使える版・使っている版）。実データのグラフは
    「データのみ」を使う（9/27 社長「グラフの精度は大切」）。
    """
    plain_only = {"chart_restyled": False, "chart_variants": ["plain"], "chart_variant": "plain"}
    if not defaults.get("chart_ai_restyle"):
        return plain_only
    snap = next((r for r in load_json(job_dir / "rows_progress.json", {"rows": []}).get("rows", [])
                 if r.get("no") == no), {})
    openai_key = ch_keys.get("openai") or os.environ.get("OPENAI_API_KEY", "")
    if not openai_key:
        return plain_only
    try:
        import openai
        from chart_restyle import restyle_chart_file
        from generator import resolve_openai_image_model, backdrop_key
        from utils import get_anthropic_client
        params = manifest or job_state or {}
        cref = (defaults.get("character_ref") or "").strip()
        cref_path = str(PROJECT_ROOT / cref) if cref and (PROJECT_ROOT / cref).exists() else ""
        res = restyle_chart_file(
            job_dir / "images", no,
            openai_client=openai.OpenAI(api_key=openai_key, timeout=300, max_retries=1),
            verify_client=get_anthropic_client(ch_keys.get("anthropic", "")),
            model=resolve_openai_image_model(params.get("openai_model"), defaults.get("openai_image_model")),
            quality=params.get("openai_quality") or defaults.get("openai_quality") or "medium",
            style_lock_text=_style_lock_text_for(defaults, manifest, job_state),
            reference_path=cref_path,
            sentence=sentence,
            log=lambda *a, **k: None,
            keep_plain=bool((spec or snap.get("chart_spec") or {}).get("research")),
            backdrop=backdrop_key({**snap, "index": no}),
        )
        return {"chart_restyled": res.get("variant") == "screen",
                "chart_variants": res.get("variants") or ["plain"],
                "chart_variant": res.get("variant") or "plain"}
    except Exception:
        return plain_only


def _regenerate_render_chart(job_dir, no, snap_row, ch_keys, defaults, extra="", force_route=None, route_reason=None):
    """v3: chart 行（決定論レンダ）を再生成。

    1) 保存済み chart_spec があり追加指示が無ければ、その spec をそのまま描き直す
       （決定論・確実に同じグラフ）。
    2) 保存 spec が無い（旧ジョブ）or 追加指示あり → 文（＋指示）から spec を抽出し直す。
       追加指示は block_context に足すので、ユーザーが数値を補えば原文照合も通る。
    """
    from renderer import render_chart
    from row_generation import by_hand
    row = snap_row or {}
    chart_theme = defaults.get("chart_theme")
    out = job_dir / "images" / f"{no}.png"
    saved_spec = row.get("chart_spec")

    # 1) 保存 spec をそのまま再描画（追加指示が無いとき）
    manifest = load_json(job_dir / "manifest.json", {})
    job_state = load_json(job_dir / "job.json", {})
    if saved_spec and not extra:
        try:
            if render_chart(saved_spec, out, theme=chart_theme):
                variants = _restyle_regenerated_chart(job_dir, no, ch_keys, defaults, manifest, job_state,
                                                      sentence=row.get("sentence", ""), spec=saved_spec)
                _update_regen_snapshot(job_dir, no, True, filename=f"{no}.png", engine="render",
                                      route=force_route, route_reason=route_reason,
                                      extra=by_hand(row, "chart", **variants))
                return jsonify({"ok": True, "no": no, "filename": f"{no}.png",
                                "route": force_route,
                                "ts": datetime.now().strftime("%H%M%S")})
        except Exception:
            pass  # 失敗したら抽出し直しへフォールバック

    # 2) 抽出し直し（旧ジョブ or 追加指示で数値・体裁を変えたいとき）
    from utils import get_anthropic_client
    from router import extract_chart_specs
    sentence = (row.get("sentence") or "").strip()
    if not sentence and not saved_spec:
        return jsonify({"error": "グラフ再生成に必要な文が見つかりません（データが消えた可能性）"}), 404
    ctx = row.get("block_text") or ""
    if extra:
        ctx = (ctx + "\n" + extra).strip()  # 追加指示を文脈に（数値を補える＝原文照合も通る）
    spec = None
    if sentence:
        try:
            client = get_anthropic_client(ch_keys.get("anthropic", ""))
            specs = extract_chart_specs(client, [{"no": no, "sentence": sentence, "block_text": ctx}])
            spec = specs.get(no)
        except Exception as e:
            if not saved_spec:
                return jsonify({"error": f"グラフの数値抽出に失敗: {str(e)[:140]}"}), 500
    spec = spec or saved_spec  # 抽出できなければ保存 spec にフォールバック
    if not spec:
        return jsonify({"error": "この文からグラフ化できる数値が読み取れませんでした。再生成ダイアログに数値（例: ロシア 6.3%, NATO 2.1%）を書くと作り直せます。"}), 422
    try:
        ok = bool(render_chart(spec, out, theme=chart_theme))
    except Exception as e:
        return jsonify({"error": f"グラフ描画に失敗: {str(e)[:140]}"}), 500
    if not ok:
        return jsonify({"error": "グラフ描画に失敗しました"}), 500
    variants = _restyle_regenerated_chart(job_dir, no, ch_keys, defaults, manifest, job_state,
                                          sentence=row.get("sentence", ""), spec=spec)
    # 描いた数字も残す。残さないと、次に指示なしで作り直した時に、直す前の数字のグラフへ戻る
    _update_regen_snapshot(job_dir, no, True, filename=f"{no}.png", engine="render",
                          route=force_route, route_reason=route_reason,
                          extra=by_hand(row, "chart", chart_spec=spec, chart_research=spec.get("research"), **variants))
    return jsonify({"ok": True, "no": no, "filename": f"{no}.png",
                    "route": force_route, "ts": datetime.now().strftime("%H%M%S")})


def _regenerate_render_map(job_dir, no, snap_row, ch_keys, defaults, extra="", force_route=None, route_reason=None):
    """v3: map 行（決定論レンダ）を再生成。保存 map_spec を優先、無ければ抽出し直す。"""
    from renderer import render_map
    from row_generation import by_hand
    row = snap_row or {}
    chart_theme = defaults.get("chart_theme")
    out = job_dir / "images" / f"{no}.png"
    saved_spec = row.get("map_spec")

    if saved_spec and not extra:
        try:
            if render_map(saved_spec, out, theme=chart_theme):
                _update_regen_snapshot(job_dir, no, True, filename=f"{no}.png", engine="render",
                                      route=force_route, route_reason=route_reason, extra=by_hand(row, "map"))
                return jsonify({"ok": True, "no": no, "filename": f"{no}.png",
                                "route": force_route,
                                "ts": datetime.now().strftime("%H%M%S")})
        except Exception:
            pass

    from utils import get_anthropic_client
    from router import extract_map_specs
    sentence = (row.get("sentence") or "").strip()
    if not sentence and not saved_spec:
        return jsonify({"error": "地図再生成に必要な文が見つかりません（データが消えた可能性）"}), 404
    ctx = row.get("block_text") or ""
    if extra:
        ctx = (ctx + "\n" + extra).strip()
    spec = None
    if sentence:
        try:
            client = get_anthropic_client(ch_keys.get("anthropic", ""))
            specs = extract_map_specs(client, [{"no": no, "sentence": sentence, "block_text": ctx}])
            spec = specs.get(no)
        except Exception as e:
            if not saved_spec:
                return jsonify({"error": f"地図の地名抽出に失敗: {str(e)[:140]}"}), 500
    spec = spec or saved_spec
    if not spec:
        return jsonify({"error": "この文から地図化できる国・地域が特定できませんでした。再生成ダイアログに国名を書くと作り直せます。"}), 422
    try:
        ok = bool(render_map(spec, out, theme=chart_theme))
    except Exception as e:
        return jsonify({"error": f"地図描画に失敗: {str(e)[:140]}"}), 500
    if not ok:
        return jsonify({"error": "地図描画に失敗しました（対象の国/地域を特定できませんでした）"}), 500
    _update_regen_snapshot(job_dir, no, True, filename=f"{no}.png", engine="render",
                          route=force_route, route_reason=route_reason, extra=by_hand(row, "map", map_spec=spec))
    return jsonify({"ok": True, "no": no, "filename": f"{no}.png",
                    "route": force_route, "ts": datetime.now().strftime("%H%M%S")})


def _regenerate_web_photo(job_dir, no, snap_row, ch_keys, defaults, wish=""):
    """1件だけWeb画像検索してサムネイルを保存する（種類を Web写真 に変えた時・Web写真の場面を作り直す時）。

    wish は作り直しの指示。探す言葉を決める時に使う。
    """
    from row_generation import by_hand
    from utils import get_anthropic_client
    from web_searcher import run_web_search_for_selections, download_thumbnail
    row = snap_row or {}
    sentence = (row.get("sentence") or "").strip()
    if not sentence:
        return jsonify({"error": "Web写真検索に必要な文が見つかりません"}), 404
    client = get_anthropic_client(ch_keys.get("anthropic", ""))
    selections = [{"no": no, "query": f"{wish} {sentence}".strip()[:40], "topic": (wish or sentence)[:24], "sentence": sentence}]
    if defaults.get("photo_source") in ("commons", "commons_then_quote"):
        # 写真を Commons に限るチャンネル（カラクリ経済学）は、1枚の作り直しも Commons から、
        # 写っているものを確かめて使う（2026-09-28。自動の経路と同じ決まり）
        from commons_searcher import run_commons_search_for_selections, suggest_query
        if row.get("web_query") and not wish:
            selections[0].update(query=row["web_query"], topic=row.get("web_query_topic") or row["web_query"])
        else:
            hint = suggest_query(client, f"{sentence[:150]}（探したい写真: {wish[:40]}）" if wish else sentence, row.get("block_text", ""))
            if hint:
                selections[0].update(query=hint["query"], topic=hint.get("topic") or hint["query"])
        found = run_commons_search_for_selections(client, selections, max_workers=1)
        info = found.get(no) or {}
        if not info and defaults.get("photo_source") == "commons_then_quote":
            from quote_searcher import run_quote_search_for_selections
            info = run_quote_search_for_selections(client, selections, max_workers=1).get(no) or {}
        if not info:
            return jsonify({"error": "Commons（自由に使える写真）でも引用できる公式サイト・報道でも、"
                                     "この文に当てはまる写真が見つかりませんでした"}), 422
    else:
        results = run_web_search_for_selections(
            client,
            selections,
            max_workers=1,
            log=lambda *args, **kwargs: None,
            profile=defaults.get("web_search_profile", ""),
        )
        info = results[0] if results else {}
    thumb_url = info.get("thumb_url", "")
    if not thumb_url:
        return jsonify({"error": "Web写真候補は見つかりましたが、表示用サムネイルを取得できませんでした"}), 422
    fname = f"{no}.jpg"
    if not download_thumbnail(thumb_url, job_dir / "images" / fname):
        return jsonify({"error": "Web写真サムネイルの保存に失敗しました"}), 500
    _update_regen_snapshot(
        job_dir,
        no,
        True,
        filename=fname,
        engine="web",
        route="web_photo",
        route_reason="Web写真を探し直しました",
        extra=by_hand(None, web_fallback=False, web_picked="", web_material_type=info.get("material_type", ""), **{
            "web_source_url": info.get("source_url", ""),
            "web_thumb_url": thumb_url,
            "web_local_file": fname,
            "web_topic": info.get("topic", ""),
            "web_source_title": info.get("source_title", ""),
            "web_source_type": info.get("source_type", ""),
            # Commons のライセンス・クレジット（CSV / credits.txt 用。自動の経路と同じ項目）
            "license": info.get("license", ""),
            "attribution": info.get("attribution", ""),
            "commons_page_url": info.get("commons_page_url", ""),
            "web_note": info.get("photo_note", ""),
        }),
    )
    return jsonify({"ok": True, "no": no, "filename": fname, "route": "web_photo", "ts": datetime.now().strftime("%H%M%S")})


def _chart_variant_rows(job_dir) -> dict:
    """版を持つグラフの行 {no: 行}（コードで描いたグラフで、2つの版があるもの）。"""
    return {r.get("no"): r for r in load_json(job_dir / "rows_progress.json", {"rows": []}).get("rows", [])
            if r.get("route") == "chart" and r.get("engine") == "render"
            and len(r.get("chart_variants") or []) >= 2}


@app.route("/api/chart_variant/<job_id>/<int:no>", methods=["POST"])
@login_required
@_one_picture
def api_chart_variant(job_id, no):
    """グラフの「データのみ」と「先生が紹介」を入れ替える（2026-09-28 社長・新居先生）。"""
    from chart_restyle import use_chart_variant
    job_dir = _safe_job_dir(job_id)
    if not job_dir or not job_dir.exists():
        return jsonify({"error": "ジョブが見つかりません"}), 404
    variant = str((request.get_json(silent=True) or {}).get("variant") or "")
    row = _chart_variant_rows(job_dir).get(no)
    if not row or variant not in row.get("chart_variants", []):
        return jsonify({"error": "このグラフには選べる版がありません"}), 400
    if not use_chart_variant(job_dir, no, variant):
        return jsonify({"error": "版のファイルが見つかりません"}), 404
    _update_regen_snapshot(job_dir, no, True, extra={"chart_variant": variant,
                                                     "chart_restyled": variant == "screen"})
    return jsonify({"ok": True, "no": no, "filename": f"{no}.png", "variant": variant,
                    "ts": datetime.now().strftime("%H%M%S")})


def _chart_alternate_files(result_dir, rows) -> list:
    """ZIP に入れる「使っていない方の版」: [(ファイル, ZIP内の名前)]。"""
    from chart_restyle import variant_path, VARIANT_LABELS
    out = []
    live = _chart_variant_rows(result_dir)  # 入れ替え後の状態は rows_progress.json にある
    for listed in rows:
        r = live.get(listed.get("no"))
        if not r:
            continue
        current = r.get("chart_variant") or "plain"
        for v in r.get("chart_variants") or []:
            p = variant_path(result_dir, r["no"], v)
            if (v != current and v in VARIANT_LABELS and p.is_file()
                    and contained_path(result_dir, p.relative_to(result_dir).as_posix()) is not None):
                out.append((p, f"グラフの別版/{r['no']}_{VARIANT_LABELS[v]}.png"))
    return out


@app.route("/api/regenerate/<job_id>/<int:no>", methods=["POST"])
@login_required
@_one_picture
def api_regenerate(job_id, no):
    """指定シーン(№)の画像を1枚だけ作り直す。

    - chart（決定論レンダ）: 文から spec を再抽出して renderer で描き直す
    - それ以外（illustration / realphoto / diagram など）: AI で作り直す
    任意で extra_instruction（追加指示）を受け取り、プロンプト末尾に足して再生成できる。
    """
    from generator import run_parallel_generation, PROVIDER_NANOBANANA
    job_dir = OUTPUT_DIR / job_id
    if not job_dir.exists():
        return jsonify({"error": "ジョブのデータがサーバー上にありません（再デプロイ等で消えた可能性）。お手数ですが再生成してください。"}), 404
    records = [load_json(job_dir / name, {}) for name in ("job.json", "manifest.json")]
    chosen = request.form.get("force_route") or request.form.get("diagram_edit") == "1"
    if any(map(channel_diagrams.by_engine, records)) or not chosen and any(r.get("diagram_options") for r in records):
        # 図解モードの回には、文ごとの指示文が無い。種類も設計も選ばない「再生成」は必ず「見つかりません」になり、
        # 描けている場面にも失敗の印が付いていた。図解スタジオと同じ作り方の回は、描き方が別なのでここでは直さない
        return jsonify({"error": "図解モードの回は、「候補を比較・採用する」の画面で直してください。"}), 409
    if refused := _no_room():
        return refused
    _preserve_before_regen(job_dir, no)

    # manifest があればそれを、無ければ job.json を params に使う（生成中でも動くように）
    manifest = load_json(job_dir / "manifest.json", {})
    job_state = load_json(job_dir / "job.json", {})
    params = manifest or job_state
    prompts = load_json(job_dir / "prompts.json", {"rows": []}).get("rows", [])
    snap_all = load_json(job_dir / "rows_progress.json", {"rows": []}).get("rows", [])
    target = next((r for r in prompts if r.get("no") == no), None)
    snap_row = next((r for r in snap_all if r.get("no") == no), None)
    if not (target or {}).get("prompt") and (snap_row or {}).get("prompt") and snap_row.get("engine") == "ai":
        # 写真が見つからず AI が代わりに描く文は、指示文が画面の記録にだけある。以前は「見つかりません」で直せなかった
        target = dict(snap_row)
    extra = (request.form.get("extra_instruction", "") or "").strip()
    force_route = (request.form.get("force_route", "") or "").strip()
    diagram_edit = request.form.get("diagram_edit", "") == "1"
    forceable_routes = {"web_photo", "realphoto", "diagram", "chart", "illustration", "skip"}
    if force_route and force_route not in forceable_routes:
        return jsonify({"error": f"この再生成で指定できないルートです: {force_route}"}), 400

    # Allocation can intentionally reuse the preceding image or show no image.
    # Bulk retry must not turn these rows into a missing-prompt failure. Explicit
    # route changes/edits still enter the normal generation path below.
    from row_generation import by_hand, non_image_status, shows_photo
    idle_status = non_image_status(snap_row, target)
    if idle_status and not force_route and not diagram_edit:
        return jsonify({"ok": True, "no": no, "skipped": True, "status": idle_status})

    diagram_fields = {k: request.form[k] for k in ("diagram_labels", "diagram_structure",
                      "diagram_visual_goal", "diagram_relationships") if diagram_edit and request.form.get(k)}
    production_history.remember_regeneration(job_dir, no, extra, force_route, diagram_edit, target, diagram_fields)
    # チャンネル設定・キーを解決（再生成も該当チャンネルの設定で）
    channel_id = params.get("channel_id", "default")
    channel = get_channel(channel_id)
    ch_keys = resolve_channel_keys(channel)
    defaults = _job_defaults(job_dir, channel)
    allow_maps = bool(defaults.get("allow_maps", False))
    # 世界観ロック（1枚の作り直しでも、同じ回の画像と同じ世界観で描く）
    style_lock_text = _style_lock_text_for(defaults, manifest, job_state)

    # 対象行のルート/エンジン（snapshot 優先：chart/map は render エンジン）
    route = (snap_row or {}).get("route") or (target or {}).get("route") or (target or {}).get("type") or ""
    engine = (snap_row or {}).get("engine") or ""
    original_route = route
    if diagram_edit and not force_route:
        force_route = "diagram"
    if force_route:
        route = force_route
        engine = "ai"

    route_reason = ""
    if force_route:
        route_reason = f"{original_route or 'unknown'} から {force_route} へルート変更して再生成"
    elif route == "map" and not allow_maps:
        force_route = "diagram"
        route = "diagram"
        engine = "ai"
        route_reason = "地図なし設定: map から位置関係図解へ再生成"

    if force_route == "skip":
        _update_regen_snapshot(
            job_dir,
            no,
            True,
            engine="none",
            route="skip",
            route_reason=route_reason,
            status="skipped",
            extra=by_hand(snap_row, "skip"),
        )
        return jsonify({"ok": True, "no": no, "route": "skip", "skipped": True, "ts": datetime.now().strftime("%H%M%S")})
    if force_route == "web_photo" or (route == "web_photo" and not force_route):
        # Web写真の場面の「再生成」は、写真を探し直す。以前は「AI生成用プロンプトが見つかりません」で失敗の印が付いた
        return _regenerate_web_photo(job_dir, no, snap_row, ch_keys, defaults, extra)
    if force_route == "chart":
        return _regenerate_render_chart(job_dir, no, snap_row, ch_keys, defaults, extra,
                                        force_route="chart", route_reason=route_reason)
    # ===== v3: chart は決定論レンダ（AIプロンプトを持たない）→ 抽出し直して描き直す =====
    if not force_route and route == "chart" and (engine == "render" or defaults.get("chart_engine") == "render"):
        return _regenerate_render_chart(job_dir, no, snap_row, ch_keys, defaults, extra)
    if allow_maps and not force_route and route == "map" and (engine == "render" or defaults.get("map_engine") == "render"):
        return _regenerate_render_map(job_dir, no, snap_row, ch_keys, defaults, extra)

    # ===== AI 生成（illustration / realphoto / diagram など）=====
    if (not target or not target.get("prompt")) and not force_route:
        msg = ""
        if not prompts:
            msg = "プロンプト情報が見つかりません（まだ生成準備中か、データが消えています）"
        else:
            msg = f"№{no} のAI生成用プロンプトが見つかりません（chart/map は数値・地名のある文のみ再生成可）"
        _mark_regen_failed(job_dir, no, msg, route=route, route_reason=route_reason)
        return jsonify({"error": msg}), 404

    route = route or "illustration"
    # 簡易の指示文（AI の答えが間に合わなかった文）のまま描き直しても、同じような絵しか出ない。指示文から頼み直す
    renewed = False
    # 図解モードの回は、選んだ要所の文しか持っていない。離れた文どうしを、続きの台本として読ませない
    script = None if any(r.get("diagram_options") for r in records) else material_store.source_rows(job_dir)
    if target and target.get("prompt_fallback") and not force_route and not diagram_edit:
        renewed = _renew_simple_prompt(job_dir, target, params, defaults, ch_keys, style_lock_text, script)
        if renewed and scene_plan.is_planned(target):
            route = target["type"]  # 描く前の設計が、図解と場面の絵を選び直した（まとめて作る時と同じ）
    if force_route and (not target or not target.get("prompt") or original_route != force_route):
        from utils import get_anthropic_client
        from prompter import generate_all_prompts
        source_row = dict(snap_row or target or {})
        sentence = (source_row.get("sentence") or "").strip()
        if not sentence:
            msg = "ルート変更再生成に必要な文が見つかりません"
            _mark_regen_failed(job_dir, no, msg, route=route, route_reason=route_reason)
            return jsonify({"error": msg}), 404
        source_row.update({
            "no": no,
            "route": force_route,
            "type": force_route,
            "sentence": sentence,
            "block_text": source_row.get("block_text", ""),
            "chapter_title": source_row.get("chapter_title", ""),
        })
        try:
            client = get_anthropic_client(ch_keys.get("anthropic", ""))
            base_user_instructions = (
                params.get("user_instructions")
                or defaults.get("user_instructions", "")
                or ""
            )
            regen_worldview_desc = (
                style_lock_text
                or params.get("worldview_desc")
                or defaults.get("worldview_desc", "")
                or ""
            )
            generated_prompts = generate_all_prompts(
                client,
                [source_row],
                title=params.get("title") or "センテンス図解",
                user_instructions=_forced_route_user_instructions(force_route, base_user_instructions),
                style_preset=params.get("style_preset", "flat_infographic"),
                worldview_desc=regen_worldview_desc,
                max_workers=1,
                log=lambda *args, **kwargs: None,
                style_lock=bool(style_lock_text),
                script=script,
            )
        except Exception as e:
            generated_prompts = []
            source_row["prompt"] = (
                "Create a simple, clear educational diagram that explains the following Japanese sentence. "
                "Use icons, arrows, and 2-4 labeled boxes. Do not create a chart or graph. "
                "Keep it easy to understand at a glance. Sentence: " + sentence
            )
            source_row["allowed_terms"] = []
            source_row["character"] = False
            source_row["type"] = force_route
            source_row["route"] = force_route
            source_row["prompt_error"] = str(e)[:120]
            if scene_plan.is_planned(source_row):
                source_row["diagram_blueprint"] = {}  # 簡易の指示文を、前の種類の設計で描かせない
        target = (generated_prompts[0] if generated_prompts else source_row)
        target["route"] = force_route
        target["type"] = force_route
        if force_route == "realphoto" and defaults.get("realphoto_after_photo"):
            target["prompt"] = f"{target.get('prompt') or ''}\n\n{STAND_IN_PHOTO_RULE}"  # 写真が無い時の代わりと、同じ決まりで描く
        _save_regen_prompt(job_dir, target)

    note = ""
    if diagram_edit:
        target = dict(target or snap_row or {"no": no})
        bp = dict(target.get("diagram_blueprint") or {})
        bp.pop("board", None)  # ここからは画像AIが描く。コードで描いた図の設計を残すと、絵と食い違う
        labels_raw = (request.form.get("diagram_labels", "") or "").strip()
        planned = scene_plan.is_planned(target)
        # 1行に1つ。1行に並べて書いた時は「、」「,」でも分けるが、「9,352円」は割らない。設計のある場面の言葉には
        # 「あれ、もう終わり？」のように「、」が入るので、行だけで分ける
        labels = [x.strip() for x in re.split(r"\n" if planned else r"\n|、|,(?!\d)|(?<!\d),", labels_raw) if x.strip()][:6]
        structure = (request.form.get("diagram_structure", "") or "").strip()
        visual_goal = (request.form.get("diagram_visual_goal", "") or "").strip()
        relationships_raw = (request.form.get("diagram_relationships", "") or "").strip()
        relationships = [x.strip() for x in relationships_raw.splitlines() if x.strip()]
        relabel = bool(labels) or (planned and "diagram_labels" in request.form)  # 欄を空にして送ったら、文字なしの絵にする
        if planned:
            if structure == "relationship" and not relationships and bp.get("form") not in ("versus", "flow"):
                structure = ""  # 画面の初めの値。数字の札など、つなぐ物の無い設計に「関係図」を頼まない
            if relabel:
                target["prompt"] = scene_plan.with_texts(target.get("prompt") or "", target.get("allowed_terms"), labels)
        if structure:
            bp["structure"] = structure
        if visual_goal:
            bp["visual_goal"] = visual_goal
            if bp.get("plan"):
                bp["point"] = visual_goal  # 見直しと次の候補も、人が直した「伝えること」で見る
        if relabel:
            bp["labels"] = labels
            target["allowed_terms"] = labels
        if relationships:
            bp["relationships"] = relationships[:4]
        target["diagram_blueprint"] = bp
        target["route"] = "diagram"
        target["type"] = "diagram"
        route = "diagram"
        force_route = "diagram"
        engine = "ai"
        edit_note = (
            "Editor-adjusted diagram blueprint. Regenerate as a clear diagram using this blueprint exactly. "
            f"Structure: {bp.get('structure', '')}. Visual goal: {bp.get('visual_goal', '')}. "
            f"Labels: {', '.join(bp.get('labels') or [])}. Relationships: {'; '.join(bp.get('relationships') or [])}. "
            "Keep labels short, readable, non-overlapping, and only use the listed Japanese labels."
        )
        note = edit_note
        route_reason = route_reason or "編集UIで図解設計を調整して再生成"
        _save_regen_prompt(job_dir, target)

    prompt_text = target.get("prompt", "")
    shows_character = bool(target.get("character", False)) and route == "illustration"
    without_professor = False
    if (extra or note) and scene_plan.is_planned(target):
        # 設計の「この言葉を必ず書く」より、人の依頼を強くする。「先生は描かない」の時は、先生の見本も渡さない
        # （見るのは人が書いた依頼だけ。図解設計の欄の「先生が不要な支出を指さす」などで、先生を消さない）
        prompt_text, asked, without_professor = scene_plan.without_professor(prompt_text, extra)
        if without_professor:
            shows_character = False
            target = dict(target, prompt=prompt_text, character=False)  # 描けたら記録にも残す（次の候補で先生が戻らない）
        prompt_text += "\n" + scene_plan.editor_request(f"{asked}\n{note}")
        extra = extra or note
    elif extra or note:
        extra = f"{extra}\n{note}".strip()
        prompt_text = f"{prompt_text}\n\nAdditional instruction: {extra}"
    # 新しい指示文で描く時は、簡易の指示で描いた絵を元にしない（元にすると、その構図のまま少し直るだけになる）。
    # Web写真を AI の絵に替える時も、写真を元にしない（他人の写真を描き写した絵になり、出典も要る）
    edit_image_path = (None if renewed or shows_photo(snap_row)
                       else _find_existing_scene_image(job_dir, no, snap_row=snap_row, target=target))
    if edit_image_path:
        prompt_text = (
            "Refine the attached existing image instead of generating a completely new one. "
            "Keep the same composition, style, main objects, and overall idea. "
            "Only make minimal improvements requested by the prompt, especially fixing "
            "Japanese text mistakes, text overlap, readability, and small layout defects.\n\n"
            + prompt_text
        )

    _tp_saved = {"type_providers": params.get("type_providers") or defaults.get("type_providers") or {}}
    type_providers, _ = _effective_type_providers(_tp_saved, ch_keys)  # キー未設定指定は代替
    provider = type_providers.get(route) or params.get("provider", PROVIDER_NANOBANANA)
    if provider not in VALID_PROVIDERS:
        provider = PROVIDER_NANOBANANA
    openai_quality = params.get("openai_quality") or defaults.get("openai_quality") or "medium"
    openai_model = resolve_openai_image_model(params.get("openai_model"), defaults.get("openai_image_model"))
    style_preset = params.get("style_preset", "flat_infographic")

    # キャラ固定の参照画像（チャンネル設定）。先生が描かれる illustration のみ使用。
    character_ref_path = ""
    _cref = defaults.get("character_ref", "").strip()
    if _cref:
        _crp = PROJECT_ROOT / _cref
        if _crp.exists():
            character_ref_path = str(_crp)

    entry = {
        "index": no,
        "prompt": prompt_text,
        "type": route,
        "section": target.get("chapter_title", ""),
        # 背景の色は段落ごと（generator.backdrop_key）。作り直しても元と同じ色にする
        "chapter_index": target.get("chapter_index"),
        "block_index": target.get("block_index"),
        "excerpt": target.get("sentence", ""),
        "keypoint": (target.get("sentence", "") or "")[:30],
        "allowed_terms": target.get("allowed_terms", []),
        "diagram_blueprint": target.get("diagram_blueprint", {}),
        "suasi_pose": target.get("suasi_pose", ""),
        "suasi_pose_reason": target.get("suasi_pose_reason", ""),
        "style": style_preset,
        "edit_source": bool(edit_image_path),
        # 元の行が先生シーン(character)なら、再生成でもキャラ固定
        "character": shows_character,
        **({"edit_subject": "ordinary"} if without_professor else {}),  # 元の絵を直す時も、先生の見本を渡さない
    }

    _update_regen_snapshot(
        job_dir,
        no,
        True,
        engine="ai",
        route=route or None,
        route_reason=route_reason or "再生成中",
        status="generating",
        extra={
            "error": "",
            "regen_started_at": datetime.now().isoformat(timespec="seconds"),
        },
    )

    try:
        results = run_parallel_generation(
            prompts=[entry],
            channel_id=channel_id,
            output_dir=job_dir / "images",
            provider=provider,
            gemini_api_key=ch_keys.get("gemini") or None,
            openai_api_key=ch_keys.get("openai") or None,
            openai_quality=openai_quality,
            openai_model=openai_model,
            concurrency=1,
            reference_image_path=character_ref_path,
            edit_image_path=str(edit_image_path) if edit_image_path else None,
            style_lock_text=style_lock_text,
            **gemini_options(params.get("gemini_thinking_level"), params.get("gemini_image_size")),
        )
    except Exception as e:
        msg = f"再生成に失敗: {str(e)[:150]}"
        _mark_regen_failed(job_dir, no, msg, route=route, route_reason=route_reason)
        return jsonify({"error": image_errors.plain(e)}), 500

    ok = bool(results and results[0].get("success") and results[0].get("filename"))
    filename = results[0].get("filename") if ok else None
    if not ok:
        msg = results[0].get("error", "生成失敗") if results else "生成失敗"
        if results and results[0].get("success") and not results[0].get("filename"):
            msg = "生成は完了しましたが、画像ファイル名が返りませんでした"
        _mark_regen_failed(job_dir, no, msg, route=route, route_reason=route_reason)
        return jsonify({"error": image_errors.plain(msg)}), 500

    success_extra = by_hand(
        snap_row, route,
        # まだ絵の無い場面を、指示なしで作っただけの時は印を付けない（続きを作る時に、ほかの絵と同じ見直しを通す）
        hand_fixed=bool(extra or force_route or edit_image_path or (snap_row or {}).get("hand_fixed")),
        regen_finished_at=datetime.now().isoformat(timespec="seconds"),
        prompt_fallback=bool(target.get("prompt_fallback")),
    )
    if diagram_edit:
        success_extra.update({
            "diagram_blueprint": target.get("diagram_blueprint", {}),
            "allowed_terms": target.get("allowed_terms", []),
        })
    if scene_plan.is_planned(target) or scene_plan.is_planned(snap_row):
        # 素材選びの「候補を生成」は、この記録の設計で描く。人が替えた種類・言葉の前の設計を残さない
        success_extra.update(prompt=target.get("prompt") or "", type=route,
                             character=bool(target.get("character")) and route == "illustration",
                             allowed_terms=target.get("allowed_terms") or [],
                             diagram_blueprint=target.get("diagram_blueprint") or {})
    if without_professor:
        _save_regen_prompt(job_dir, target)

    # rows_progress.json を更新（AI 生成は engine=ai のまま）
    _update_regen_snapshot(
        job_dir,
        no,
        ok,
        filename=filename,
        engine="ai" if force_route else None,
        route=route or None,
        route_reason=route_reason or "再生成完了",
        extra=success_extra,
    )

    # キャッシュ回避用にタイムスタンプ付き URL を返す
    return jsonify({"ok": True, "no": no, "filename": filename, "route": route, "ts": datetime.now().strftime("%H%M%S")})


# v3 Step5: ルート違いフィードバック。編集者が「この文は別ルートが正しい」と教えると、
# チャンネル別の route_feedback.jsonl に蓄積し、次回以降のルーターに few-shot として渡す。
_FEEDBACK_ROUTES = ("web_photo", "realphoto", "diagram", "chart", "illustration", "skip")


@app.route("/api/feedback/<job_id>/<int:no>", methods=["POST"])
@login_required
def api_feedback(job_id, no):
    """指定シーン(№)のルート判定が間違っていたことを記録する。

    body: correct_route（正しいルート）。文・誤判定ルート・チャンネルは
    サーバー側のジョブデータから補完して route_feedback.jsonl に追記する。
    """
    import json as _json
    correct_route = (request.form.get("correct_route", "") or "").strip()
    if correct_route not in _FEEDBACK_ROUTES:
        return jsonify({"error": f"未知のルート: {correct_route}"}), 400

    job_dir = OUTPUT_DIR / job_id
    if not job_dir.exists():
        return jsonify({"error": "ジョブのデータが見つかりません"}), 404

    # 文・誤判定ルート・チャンネルをジョブデータから取得
    prompts = load_json(job_dir / "prompts.json", {"rows": []}).get("rows", [])
    target = next((r for r in prompts if r.get("no") == no), None)
    if target is None:
        snap = load_json(job_dir / "rows_progress.json", {"rows": []})
        target = next((r for r in snap.get("rows", []) if r.get("no") == no), None)
    if target is None:
        return jsonify({"error": f"№{no} が見つかりません"}), 404

    sentence = (target.get("sentence", "") or "").strip()
    given_route = (target.get("route") or target.get("type") or "").strip()
    if given_route == correct_route:
        return jsonify({"error": "同じルートです"}), 400

    manifest = load_json(job_dir / "manifest.json", {})
    job_state = load_json(job_dir / "job.json", {})
    channel_id = manifest.get("channel_id") or job_state.get("channel_id") or "default"

    record = {
        "channel_id": channel_id,
        "sentence": sentence[:200],
        "given_route": given_route,
        "correct_route": correct_route,
        "job_id": job_id,
        "no": no,
        "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    fb_path = OUTPUT_DIR / "route_feedback.jsonl"
    try:
        with FEEDBACK_LOCK:
            with open(fb_path, "a", encoding="utf-8") as f:
                f.write(_json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        return jsonify({"error": f"保存に失敗: {str(e)[:150]}"}), 500

    return jsonify({"ok": True, "no": no, "given_route": given_route, "correct_route": correct_route})


@app.route("/results/<job_id>/<path:filename>")
@login_required
def serve_results(job_id, filename):
    result_dir = _safe_job_dir(job_id)
    path = contained_path(result_dir, filename) if result_dir else None
    if path is None or not path.is_file():
        return "結果が見つかりません", 404
    inside = path.resolve().relative_to(result_dir.resolve()).as_posix()
    if channel_access.own() is not None and not (inside in {"result.html", "sources.html"} or inside.startswith("images/")):
        return "結果が見つかりません", 404  # 記録の中には、順番待ちの時に作っていたほかの回の題が残ることがある
    return send_from_directory(str(result_dir), filename)


@app.route("/download/csv/<job_id>")
@login_required
def download_csv(job_id):
    """CSV を直接ダウンロード（Excel/Sheets 用 UTF-8 BOM 付き）"""
    result_dir = _safe_job_dir(job_id)
    csv_path = contained_path(result_dir, "result.csv") if result_dir else None
    if csv_path is None or not csv_path.is_file():
        return "CSV が見つかりません", 404
    manifest = load_json(OUTPUT_DIR / job_id / "manifest.json", {})
    title = manifest.get("title", job_id)
    safe_title = "".join(c for c in title if c not in r'\/:*?"<>|').strip()[:50] or job_id
    from material_review import extend_legacy_csv
    return send_file(
        io.BytesIO(extend_legacy_csv(result_dir, csv_path.read_text(encoding="utf-8-sig"))),
        mimetype="text/csv; charset=utf-8",
        as_attachment=True,
        download_name=f"{safe_title}_{job_id}.csv",
    )


def _rows_for_download(result_dir: Path) -> list:
    manifest = load_json(result_dir / "manifest.json", {})
    rows = manifest.get("rows") or []
    if rows:
        return rows
    return load_json(result_dir / "rows_progress.json", {"rows": []}).get("rows", [])


def _write_rows_csv_to_zip(zf: zipfile.ZipFile, rows: list, arcname: str):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["章", "ブロック", "センテンス", "№", "ビート", "推定開始", "ソース",
                "エンジン", "重要度", "表示", "画像", "URL", "URL種別", "ライセンス", "クレジット"])
    route_labels = getattr(SentencePipeline, "ROUTE_LABELS", {})
    disp = {"image": "画像", "hold": "継続", "none": "なし"}
    for r in rows:
        w.writerow([
            r.get("chapter_title", "") if r.get("sentence_index") == 0 else "",
            r.get("block_text", "") if r.get("sentence_index") == 0 else "",
            r.get("sentence", ""),
            r.get("no", ""),
            "" if r.get("beat_id") is None else r.get("beat_id"),
            r.get("est_start", "") or "",
            route_labels.get(r.get("route", ""), r.get("route", "")),
            r.get("engine", "") or "",
            r.get("importance", "") or "",
            disp.get(r.get("display", ""), "画像" if r.get("filename") else ""),
            r.get("filename", "") or r.get("web_local_file", "") or "",
            r.get("web_source_url", "") or r.get("commons_page_url", "") or "",
            r.get("web_source_type", "") or "",
            r.get("license", "") or "",
            r.get("attribution", "") or "",
        ])
    zf.writestr(arcname, "\ufeff" + buf.getvalue())


def _send_temp_zip(tmp_path, download_name: str):
    # send_file normally passes the open file straight through WSGI, skipping
    # Response.close and its callbacks. Keep streaming, but close the response
    # on both a full download and a disconnected client before removing the ZIP.
    transfer = None
    stream = hasattr(tmp_path, "read")

    def cleanup():
        try:
            if stream:
                tmp_path.close()
            else:
                os.remove(tmp_path)
        except FileNotFoundError:
            pass
        except OSError:
            logging.warning("Temporary ZIP cleanup failed")
        finally:
            memory_watch.end(transfer)

    try:
        if stream:
            tmp_path.seek(0)
            length = os.fstat(tmp_path.fileno()).st_size
        resp = send_file(tmp_path, mimetype="application/zip",
                         as_attachment=True, download_name=download_name)
        if stream:
            resp.content_length = length
    except BaseException:
        cleanup()
        raise
    transfer = memory_watch.begin("zip.send", size=resp.content_length)
    resp.direct_passthrough = False
    resp.call_on_close(cleanup)
    return resp


@app.route("/download/block/<job_id>/<int:chapter_index>/<int:block_index>")
@login_required
def download_block_zip(job_id, chapter_index, block_index):
    """指定ブロックの画像 + CSV + manifest をZIPでダウンロード。後工程で結合しやすい単位。"""
    result_dir = _safe_job_dir(job_id)
    if not result_dir or not result_dir.exists():
        return "結果が見つかりません", 404

    rows = [
        r for r in _rows_for_download(result_dir)
        if int(r.get("chapter_index") or 0) == chapter_index
        and int(r.get("block_index") or 0) == block_index
    ]
    if not rows:
        return "ブロックが見つかりません", 404

    manifest = load_json(result_dir / "manifest.json", {})
    title = manifest.get("title", job_id)
    safe_title = _safe_download_name(title, job_id)
    block_title = (rows[0].get("block_text") or f"block_{block_index + 1}").strip()
    safe_block = _safe_download_name(block_title, f"block_{block_index + 1}")
    prefix = f"ch{chapter_index:02d}_block{block_index + 1:03d}"

    import tempfile
    tmp = tempfile.NamedTemporaryFile(prefix=f"{job_id}_{prefix}_", suffix=".zip", delete=False)
    tmp_path = tmp.name
    tmp.close()

    image_names = []
    with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_STORED) as zf:
        images_dir = result_dir / "images"
        for r in rows:
            for key in ("filename", "web_local_file"):
                fname = r.get(key) or ""
                if not fname:
                    continue
                img = contained_path(result_dir, "images/" + Path(str(fname)).name)
                if img is not None and img.is_file() and img.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    arc = f"images/{img.name}"
                    if arc not in image_names:
                        zf.write(img, arc)
                        image_names.append(arc)

        for path, arc in _chart_alternate_files(result_dir, rows):
            zf.write(path, arc)
        _write_rows_csv_to_zip(zf, rows, "block.csv")
        zf.writestr("block_manifest.json", json.dumps({
            "job_id": job_id,
            "title": title,
            "chapter_index": chapter_index,
            "block_index": block_index,
            "block_order_key": prefix,
            "block_title": block_title,
            "sentence_nos": [r.get("no") for r in rows],
            "image_files": image_names,
            "merge_hint": "Sort blocks by block_order_key, then concatenate rows/images in sentence_nos order.",
        }, ensure_ascii=False, indent=2))
        zf.writestr("README.txt", (
            "このZIPは素材スタジオのブロック単位出力です。\n"
            "後で結合する場合は block_manifest.json の block_order_key 順に並べ、"
            "block.csv と images/ を結合してください。\n"
        ))

    return _send_temp_zip(
        tmp_path,
        f"{safe_title}_{job_id}_{prefix}_{safe_block}.zip",
    )


@app.route("/download/<job_id>")
@login_required
def download_zip(job_id):
    """画像一式 + CSV + manifest を ZIP でダウンロード"""
    result_dir = _safe_job_dir(job_id)
    if result_dir is None or not result_dir.is_dir():
        return "結果が見つかりません", 404

    manifest = load_json(result_dir / "manifest.json", {})
    title = manifest.get("title", job_id)
    safe_title = _safe_download_name(title, job_id)

    # ZIP はメモリ(BytesIO)ではなく一時ファイルに書き出す。
    # 大量画像(100枚超)を BytesIO に展開すると Render Free(512MB)で
    # メモリ超過 → ワーカー再起動 → ダウンロード中断/ログアウトの原因になるため。
    import tempfile
    tmp = tempfile.NamedTemporaryFile(prefix=f"{job_id}_", suffix=".zip", delete=False)
    tmp_path = tmp.name
    tmp.close()
    # 画像は既に圧縮済み(PNG/JPG)なので ZIP_STORED で CPU/メモリを節約
    with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_STORED) as zf:
        images_dir = contained_path(result_dir, "images")
        if images_dir is not None and images_dir.is_dir():
            for img in sorted(images_dir.iterdir()):
                if (contained_path(result_dir, "images/" + img.name) is not None
                        and img.is_file() and img.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")):
                    zf.write(img, f"images/{img.name}")
        # グラフの使っていない方の版（データのみ／先生が紹介）も別フォルダに入れる
        for path, arc in _chart_alternate_files(result_dir, _rows_for_download(result_dir)):
            zf.write(path, arc)
        for extra, arc in [("result.csv", "result.csv"),
                           ("result.html", "result.html"),
                           ("sources.html", "sources.html"),
                           ("sources.md", "sources.md"),
                           ("credits.txt", "credits.txt"),
                           ("manifest.json", "manifest.json"),
                           ("manuscript.txt", "manuscript.txt")]:
            p = contained_path(result_dir, extra)
            if p is not None and p.is_file():
                if extra == "result.csv":
                    from material_review import extend_legacy_csv
                    zf.writestr(arc, extend_legacy_csv(result_dir, p.read_text(encoding="utf-8-sig"), expand_adoptions=False))
                else:
                    zf.write(p, arc)

    return _send_temp_zip(tmp_path, f"{safe_title}_{job_id}.zip")


import material_routes
material_routes.register(sys.modules[__name__])
if os.environ.get("RENDER_SERVICE_ID"):
    print("[channel-diagrams] " + channel_diagrams.readiness(sys.modules[__name__]), flush=True)
# 時間のかかる4つの操作（場面の直し・その修正・作り直し・素材の別案）を「受け付け → 問い合わせ」でも返す（2026-10-14）。
# 新しい入口（Cloudflare）は応答を約100秒しか待たないため。印の無い要求は今までどおり。material_routes の後に登録する。
import studio_operations
studio_operations.register(sys.modules[__name__])


if __name__ == "__main__":
    from job_recovery import WorkerRecovery
    app.before_request(WorkerRecovery(sys.modules[__name__]))
    port = int(os.environ.get("PORT", 3002))
    print("\n" + "=" * 50)
    print("  素材スタジオ 起動中...")
    print(f"  http://localhost:{port}")
    print("=" * 50 + "\n")
    app.run(host="0.0.0.0", port=port, debug=False)
