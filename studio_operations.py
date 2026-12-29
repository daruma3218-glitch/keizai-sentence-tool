"""時間のかかる操作を「受け付け → 問い合わせ」で返す（2026-10-14）。

新しい入口（sozai.apprendre.jp）は Cloudflare を通る。Cloudflare は元のサーバーの応答を約100秒しか待たず、
場面の直し・その修正・作り直し・素材の別案はそれを超えることがある（切れても裏の処理は続くが、画面に結果が届かない）。
そこで、画面が要求に X-Studio-Async: 1 と操作の番号（X-Studio-Operation）を付けた時だけ、
  1. 受け付けてすぐ 202 と番号を返し、
  2. 届いた要求をそのまま（本文・Content-Type・クエリも同じ）このプロセスの中で裏で動かし
     （今までと同じ入口・同じログインと CSRF の確認・同じ処理を通す）、
  3. 結果（今までと同じ JSON と状態コード）を <OUTPUT_ROOT>/operations/<番号>.json に残す。
画面は GET /api/operations/<番号> を数秒ごとに問い合わせ、終わったら今までと同じように結果を扱う。
- 印を付けない古い画面・試験は、今までどおり待って返す（4つの入口の中身は変えていない）。
- 同じ番号をもう一度送っても二度は動かない（受け付けの返事だけが届かなかった時のため）。
- 同時に動かすのは limit() 件まで（既定4）。画像APIと画像展開の枠は別途プロセス全体で共有する。
  超えた分は順番待ちにし、受け付けるのは queue_limit() 件まで（既定24）。それを超えたら「混み合っています」（429）。
- 動いている間・順番待ちの間は、反映（deploy_guard）を待たせる（running_count）。
- 再起動で止まった「実行中」（持ち主のプロセスが無い・始めてから MAX_AGE_SECONDS を超えた）は「中断」として返し、
  自動では作り直さない（作り直しの行・素材の別案の受付は失敗に戻す）。
- 記録に残すのは結果（今までの応答と同じ中身）だけ。送られた画像そのものは残さない。2日たった記録は消す。
- 大きな素材候補の完了記録は同じパスで可逆圧縮する。古い形式もそのまま読める。
"""
import io
import json
import logging
import os
import re
import threading
import time
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path

import job_recovery
import material_store as store
import operation_storage
import io_rescue
import memory_watch

ASYNC_HEADER = "X-Studio-Async"
ID_HEADER = "X-Studio-Operation"
REPLAY_KEY = "studio.operation"  # 裏で動かす要求の目印（WSGI の environ。外から来る要求には付けられない）
OPERATION_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
_JOB = r"([A-Za-z0-9][A-Za-z0-9_-]{0,95})"
PATHS = (
    ("scene_fix", re.compile(r"/api/scene-fix")),
    ("scene_fix_revise", re.compile(r"/api/scene-fix/" + _JOB + r"/revise")),
    ("regenerate", re.compile(r"/api/regenerate/" + _JOB + r"/(\d{1,6})")),
    ("variant", re.compile(r"/api/material-jobs/" + _JOB + r"/variant")),
)
# 裏の要求に渡す見出し。ログイン（セッション・新しい入口の証明）と素材画面の CSRF だけ
FORWARD_HEADERS = ("Cookie", "X-Material-CSRF", "Cf-Access-Jwt-Assertion", "User-Agent", "Accept-Language")
KEEP_SECONDS = 2 * 24 * 3600
PRUNE_EVERY_SECONDS = 3600
MAX_AGE_SECONDS = 45 * 60  # 別のプロセスの「実行中」をこれより長く待たない（プロセス番号の使い回しへの備え）
INTERRUPTED = "サーバーの再起動で中断しました。自動では作り直しません。結果を確かめてから、もう一度操作してください。"
UNREADABLE = "操作の記録を読めませんでした。画面を再読み込みして結果を確かめてください。"

_LOCK = threading.Lock()
_SLOT = threading.Condition(_LOCK)  # 同時に動かす数の待ち合わせ（_LOCK を共有）
_RUNNING = {}       # 番号 → 種類（このプロセスで受け付けたもの。順番待ちも含む）
_STARTED = set()    # そのうち、動き始めたもの
_UNSAVED = {}       # 結果の保存に失敗したもの（問い合わせにはここから返す。再起動で消える）
_PRUNED = {"at": 0.0}
_PRESSURE = threading.Lock()
_LAST_ATTEMPT = {}


def _env_int(name, default):
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def limit():
    """同時に動かす数。一括生成（1枠）とは別。以前は要求のスレッド（8本）が暗黙の上限だった。"""
    return _env_int("STUDIO_OPERATIONS_MAX", 4)


def queue_limit():
    """受け付ける数（動いているもの＋順番待ち）。"""
    return max(limit(), _env_int("STUDIO_OPERATIONS_QUEUE", 24))


def running_count():
    """受け付けて、まだ結果を保存し終えていない数（順番待ちを含む）。反映はこれが0になるまで待つ。"""
    with _LOCK:
        return len(_RUNNING)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _folder(module):
    return Path(module.OUTPUT_ROOT) / "operations"


def _record_path(module, op_id):
    return _folder(module) / (op_id + ".json")


def _read(module, op_id):
    for attempt in range(20):
        try:
            return operation_storage.read(_record_path(module, op_id).read_bytes(), op_id)
        except FileNotFoundError:
            return None
        except PermissionError:
            time.sleep(0.025)  # Windows で置き換えの最中（本番の Linux では起きない）
        except (OSError, ValueError, zlib.error, RecursionError):
            break
    return {"id": op_id, "status": "unreadable"}


def _write(module, op_id, record):
    """壊れにくく書く（一時ファイル → 置き換え）。Windows では読み手が開いている間は置き換えられないので少し待つ。"""
    path = _record_path(module, op_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        text = json.dumps(record, ensure_ascii=False, indent=2)
        raw = text.encode("utf-8")
        packed = operation_storage.pack(raw, record, op_id)
        if packed is None:
            temp.write_text(text, encoding="utf-8")
        else:
            operation_storage.write_verified(temp, packed, raw, op_id)
        for attempt in range(40):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(0.025)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def match(path):
    """裏で動かせる入口なら（種類, 部分）を返す。それ以外は (None, ())。"""
    for kind, pattern in PATHS:
        found = pattern.fullmatch(path or "")
        if found:
            return kind, found.groups()
    return None, ()


def _capture(request):
    """届いた要求をそのまま写す（本文・Content-Type・クエリ）。作り直さないので、ファイル名などの書き方も同じになる。

    本文は先に読み切って控える（元の要求が終わると読めなくなるため）。form はこの控えから読める。
    大きすぎる要求は、ここで今までどおり 413 になる。読めなかった時は None（今までどおり待って返す）。
    """
    body = request.get_data(cache=True, parse_form_data=False)
    if request.content_length and len(body) != request.content_length:
        return None
    headers = {name: request.headers[name] for name in FORWARD_HEADERS if name in request.headers}
    return {"path": request.path, "query": request.environ.get("QUERY_STRING", ""), "base_url": request.host_url,
            "headers": headers, "body": body, "content_type": request.headers.get("Content-Type", "")}


def _result(code, content_type, body):
    if "json" in (content_type or ""):
        try:
            return {"status": code, "body": json.loads(body.decode("utf-8"))}
        except (UnicodeDecodeError, ValueError):
            pass
    return {"status": code, "text": body[:4000].decode("utf-8", "replace")}


def _replay(module, op_id, captured):
    from werkzeug.test import EnvironBuilder, run_wsgi_app
    try:
        builder = EnvironBuilder(path=captured["path"], base_url=captured["base_url"],
                                 query_string=captured["query"], method="POST", headers=captured["headers"],
                                 input_stream=io.BytesIO(captured["body"]), content_length=len(captured["body"]),
                                 content_type=captured["content_type"] or None,
                                 environ_overrides={REPLAY_KEY: op_id})
        try:
            environ = builder.get_environ()
        finally:
            builder.close()
        app_iter, status, headers = run_wsgi_app(module.app.wsgi_app, environ, buffered=True)
        try:
            body = b"".join(app_iter)
        finally:
            if hasattr(app_iter, "close"):
                app_iter.close()
        return _result(int(str(status).split(" ", 1)[0]), headers.get("Content-Type", ""), body)
    except Exception:
        # 例外の文には鍵や外部の応答が混じりうるので、ログにも結果にも出さない
        logging.error("A studio operation stopped with an unexpected error")
        return {"status": 500, "body": {"ok": False, "error": "処理の途中で問題が起きました。結果を確かめてから、もう一度操作してください。"}}


def _run(module, record, captured):
    op_id = record["id"]
    if record.get("job_id") and hasattr(module, "_set_job_card"):
        module._set_job_card(record["job_id"])  # 作り直しも案件の動きとして記録に残す
    try:
        with _SLOT:
            while len(_STARTED) >= limit():
                _SLOT.wait(timeout=5)
            _STARTED.add(op_id)
        started = time.monotonic()
        try:
            with memory_watch.phase("operation"):
                result = _replay(module, op_id, captured)
        finally:
            with _SLOT:
                _STARTED.discard(op_id)
                _SLOT.notify_all()
        record.update(status="done", finished_at=_now(), seconds=round(time.monotonic() - started, 1), result=result)
        try:
            _write(module, op_id, record)
        except Exception:
            logging.error("Could not save a studio operation result")
            with _LOCK:
                _UNSAVED[op_id] = dict(record)  # 問い合わせにはここから返す（「中断」と見誤らない）
        # 運用で見る行（Render の Logs）。番号の頭と結果だけ
        print(f"[operation] {record['kind']} {op_id[:8]} finished {result['status']} in {record['seconds']}s", flush=True)
    finally:
        # どんな抜け方でも一覧から外す（外れないと、反映が再起動まで止まる）
        with _LOCK:
            _RUNNING.pop(op_id, None)


def can_retry_upload(module):
    """The original POST is still in progress. Never write through a closed or unknown guard."""
    guard = getattr(module, "_deploy_guard", None)
    mode = getattr(module, "_operation_read_only", None)
    return bool(guard is not None and mode is not None and not mode() and guard.intake_open()
                and ready_after_pressure(module) and not mode() and guard.intake_open())


def ready_after_pressure(module):
    """Must be inside a counted write or a deploy guard hold, outside all job and queue locks."""
    level = store.storage_status(module.OUTPUT_ROOT)["level"]
    if level == "full":
        if not _recover_before_accept(module):
            return False
        level = store.storage_status(module.OUTPUT_ROOT)["level"]
    return level in ("ok", "low")


def _recover_before_accept(module):
    """One bounded, lossless attempt on a full disk, never under the operation lock."""
    guard = getattr(module, "_deploy_guard", None)
    mode = getattr(module, "_operation_read_only", None)

    def blocked():
        current = getattr(module, "_operation_read_only", None)
        return (guard is None or mode is None or guard is not getattr(module, "_deploy_guard", None)
                or current is None or mode() or current() or not guard.intake_open())

    # Wait outside _LOCK for a concurrent recovery, then recheck the same
    # operation and the actual free space. Never start another scan in it.
    if not _PRESSURE.acquire(timeout=1.8):
        return False
    try:
        folder = _folder(module)
        now = time.monotonic()
        if blocked():
            return False
        if now - _LAST_ATTEMPT.get(folder, -300) < 300:
            return True  # Ready to recheck, not evidence that space was freed.
        _LAST_ATTEMPT[folder] = now
        visited = set()

        def busy(key):
            return key in _RUNNING or key in _UNSAVED

        saved = operation_storage.recover_space(
            folder, OPERATION_ID, blocked, _LOCK, busy, store.MIN_VARIANT_FREE, visited)
        print(f"[operation-storage] pressure_saved_bytes={saved}", flush=True)
        if blocked() or store.storage_status(module.OUTPUT_ROOT)["level"] != "full":
            return not blocked()
        targets = operation_storage.additional_targets(
            folder, OPERATION_ID, blocked, _LOCK, busy, store.MIN_VARIANT_FREE, visited)
    except Exception as error:
        logging.warning("Storage recovery stopped: %s", type(error).__name__)
        return False
    finally:
        _PRESSURE.release()

    # Never hold the queue, deploy or recovery lock over a model round-trip.
    # A competing request can check the actual free space, but cannot begin
    # this recovery again before the existing 5-minute cooldown.
    def valid():
        return (not blocked() and not io_rescue.disabled() and _LAST_ATTEMPT.get(folder) == now
                and _folder(module) == folder
                and time.monotonic() - now < 60 and store.storage_status(module.OUTPUT_ROOT)["level"] == "full"
                and operation_storage.additional_current(targets, _LOCK, busy))

    def check():
        return io_rescue.facts(ready=valid(), equal=True, private=True, allowed=True, used=False,
                               published=False, ambiguous=False, complete=bool(targets))

    if not targets:
        return not blocked()
    # A second scan of exactly these same receipt versions is the same operation, even after a restart.
    binding = sorted((path.name, identity) for path, identity in targets.items())
    permit = io_rescue.allow("capacity", "scan", check, operation=binding, snapshot=binding)
    if not permit or not permit():
        return not blocked()
    if not _PRESSURE.acquire(blocking=False):
        return False
    try:
        if valid():
            extra = operation_storage.recover_additional(
                targets, lambda: blocked() or io_rescue.disabled(), _LOCK, busy, store.MIN_VARIANT_FREE)
            print(f"[operation-storage] secondary_saved_bytes={extra}", flush=True)
            if extra > 0 and not blocked() and store.storage_status(module.OUTPUT_ROOT)["level"] in ("ok", "low"):
                io_rescue.count("recovered")
        return not blocked()
    except Exception as error:
        logging.warning("Secondary storage recovery stopped: %s", type(error).__name__)
        return False
    finally:
        _PRESSURE.release()


def start(module, request, kind, parts):
    """受け付けて裏で動かす。戻り値は (応答の dict, 状態コード)。要求を写せない時は None（今までどおり待って返す）。"""
    op_id = request.headers.get(ID_HEADER, "")
    if not OPERATION_ID.fullmatch(op_id):
        return {"ok": False, "error": "画面を再読み込みしてから、もう一度操作してください。"}, 400
    captured = _capture(request)  # 大きすぎる要求はここで 413（Flask がそのまま返す）
    if captured is None:
        return None
    variant_request_id = request.form.get("request_id", "") if kind == "variant" else ""
    recovered = None
    while True:
        with _LOCK:
            if op_id in _RUNNING or op_id in _UNSAVED:
                return _accepted(op_id, "running" if op_id in _RUNNING else "done")
            existing = _read(module, op_id)
            if existing:
                return _accepted(op_id, existing.get("status") or "running")
            level = store.storage_status(module.OUTPUT_ROOT)["level"] if kind == "variant" else "ok"
            if level == "unknown" or (recovered is not None and (not recovered or level not in ("ok", "low"))):
                return store.CAPACITY_ERROR, 507
            if level != "full":
                if len(_RUNNING) >= queue_limit():
                    return {"ok": False, "code": "operations_busy",
                            "error": "時間のかかる操作が混み合っています。少し待ってから、もう一度押してください。"}, 429
                _RUNNING[op_id] = kind
                break
        recovered = _recover_before_accept(module)
        # The operation could have arrived on another thread while compacting.
        # Re-enter the original admission path and recheck actual disk space.
    try:
        record = {"id": op_id, "kind": kind, "path": request.path, "status": "running",
                  "owner": job_recovery.runtime_owner(), "started_at": _now()}
        if kind != "scene_fix":
            record["job_id"] = parts[0]
        else:
            record["channel_id"] = request.form.get("channel_id", "")[:40]  # 結果を見てよい人を確かめるため
        if kind == "regenerate":
            record["no"] = int(parts[1])
        if kind == "variant" and store.ID.fullmatch(variant_request_id):
            record["variant_request_id"] = variant_request_id
        _write(module, op_id, record)
        threading.Thread(target=_run, args=(module, record, captured), daemon=True, name="studio-operation").start()
    except Exception as exc:
        with _LOCK:
            _RUNNING.pop(op_id, None)
        if kind == "variant" and isinstance(exc, OSError) and exc.errno in store.NO_SPACE:
            return store.CAPACITY_ERROR, 507
        logging.error("Could not start a studio operation")
        return {"ok": False, "error": "受け付けられませんでした。もう一度押してください。"}, 500
    _prune(module)
    return _accepted(op_id, "running")


def _accepted(op_id, status):
    return {"ok": True, "operation": {"id": op_id, "status": status, "poll": "/api/operations/" + op_id}}, 202


def _age_seconds(record):
    try:
        return time.time() - datetime.fromisoformat(record["started_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def _abandoned(record):
    """このプロセスで動いていない「実行中」が、もう進まないか。

    このプロセスの記録（結果を書く前に止まった）・持ち主のプロセスがもう無い・始めてから長すぎる（プロセス番号の
    使い回しで「生きている」と見誤る時への備え）のどれか。
    """
    owner = record.get("owner")
    me = job_recovery.runtime_owner()
    if isinstance(owner, dict) and owner.get("pid") == me["pid"] and owner.get("nonce") == me["nonce"]:
        return True
    if not job_recovery.owner_alive(owner):
        return True
    age = _age_seconds(record)
    return age is None or age > MAX_AGE_SECONDS


def _cleanup(module, record):
    """中断した操作が残した「作成中」を失敗に戻す（画面が作成中のまま固まらないように）。作り直しはしない。"""
    try:
        job_dir = module._safe_job_dir(record.get("job_id", "")) if record.get("job_id") else None
        if not job_dir or not job_dir.is_dir():
            return
        if record.get("kind") == "regenerate" and isinstance(record.get("no"), int):
            rows = (module.load_json(job_dir / "rows_progress.json", {"rows": []}) or {}).get("rows", [])
            row = next((r for r in rows if r.get("no") == record["no"]), None)
            if row and row.get("status") == "generating":
                module._mark_regen_failed(job_dir, record["no"], "サーバーの再起動で作り直しが中断しました。もう一度押してください。")
        elif record.get("kind") == "variant" and record.get("variant_request_id"):
            with store.LOCK:
                lib = store.load_library(job_dir)
                pending = lib["requests"].get(record["variant_request_id"])
                if pending and pending.get("status") == "running":
                    pending.update(status="failed", finished_at=store.now(), interrupted=True)
                    store.commit_library(job_dir, lib, "operation_interrupted",
                                         {"request_id": record["variant_request_id"]})
    except Exception:
        logging.error("Could not reset a studio operation left running")


def _interrupt_if_abandoned(module, op_id):
    with _LOCK:
        if op_id in _RUNNING or op_id in _UNSAVED:
            return _UNSAVED.get(op_id) or _read(module, op_id)
        record = _read(module, op_id)
        if not record or record.get("status") != "running" or not _abandoned(record):
            return record
        record.update(status="interrupted", finished_at=_now())
        try:
            _write(module, op_id, record)
        except OSError:
            logging.error("Could not save an interrupted studio operation")
    _cleanup(module, record)
    return record


def record(module, op_id):
    """控えてある記録。受け付けた直後でまだ無い時は None。"""
    with _LOCK:
        found = _UNSAVED.get(op_id)
    found = _read(module, op_id) if found is None else found
    return found if isinstance(found, dict) else None


def status(module, op_id):
    """問い合わせの応答。戻り値は (応答の dict, 状態コード)。"""
    if not OPERATION_ID.fullmatch(op_id or ""):
        return {"ok": False, "error": "この操作は受け付けられていません。もう一度押してください。"}, 404
    with _LOCK:
        running = op_id in _RUNNING
        waiting = running and op_id not in _STARTED
        record = _UNSAVED.get(op_id)
    if record is None:
        record = _read(module, op_id)
    if record is None:
        if running:  # 受け付けた直後（記録を書く前）
            return {"ok": True, "id": op_id, "status": "running", "waiting": waiting, "elapsed": 0}, 200
        return {"ok": False, "error": "この操作は受け付けられていません。もう一度押してください。"}, 404
    if record.get("status") == "running" and not running:
        record = _interrupt_if_abandoned(module, op_id) or record
    state = record.get("status")
    if state == "running":
        age = _age_seconds(record)
        return {"ok": True, "id": op_id, "status": "running", "waiting": waiting,
                "elapsed": None if age is None else max(0, int(age))}, 200
    if state == "done" and isinstance(record.get("result"), dict):
        return {"ok": True, "id": op_id, "status": "done", "result": record["result"]}, 200
    if state == "interrupted":
        return {"ok": True, "id": op_id, "status": "interrupted", "error": INTERRUPTED}, 200
    # 読めない記録は終わった扱いにする（画面が待ち続けないように）
    return {"ok": True, "id": op_id, "status": "unknown", "error": UNREADABLE}, 200


def _prune(module, force=False):
    now = time.time()
    if not force and now - _PRUNED["at"] < PRUNE_EVERY_SECONDS:
        return
    _PRUNED["at"] = now
    folder = _folder(module)
    if not folder.is_dir():
        return
    for path in folder.glob("*.json"):
        try:
            with _LOCK:
                if path.stem not in _RUNNING and now - path.stat().st_mtime > KEEP_SECONDS:
                    path.unlink()
        except OSError:
            continue


def compact_on_start(module, read_only):
    """稼働中の単一ワーカーだけで旧形式の完了記録を圧縮。起動や閲覧を待たせない。"""
    module._operation_read_only = read_only
    @memory_watch.phase("storage.scan")
    def compact():
        try:
            operation_storage.compact_existing(
                _folder(module), OPERATION_ID, read_only, _LOCK,
                lambda op_id: op_id in _RUNNING or op_id in _UNSAVED)
        except Exception as exc:
            logging.warning("Operation storage check stopped: %s", type(exc).__name__)
        try:
            import material_space
            module._space_snapshot = material_space.scan(module, read_only)
        except Exception as exc:
            logging.warning("Material storage check stopped: %s", type(exc).__name__)
        finally:
            import material_vault
            module._space_checked = True
            material_vault.WAKE.set()

    if not read_only():
        module._space_checked = False
        threading.Thread(target=compact, daemon=True, name="operation-storage").start()


def sweep(module):
    """起動した時に、前のプロセスが残した「実行中」を「中断」にする（作成中の行・受付も失敗に戻す）。"""
    folder = _folder(module)
    if not folder.is_dir():
        return []
    changed = []
    for path in sorted(folder.glob("*.json")):
        if not OPERATION_ID.fullmatch(path.stem):
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and record.get("status") == "running":
            if (_interrupt_if_abandoned(module, path.stem) or {}).get("status") == "interrupted":
                changed.append(path.stem)
    _prune(module, force=True)
    return changed


def register(module):
    from flask import jsonify, request, session
    app = module.app
    try:
        changed = sweep(module)
        if changed:
            logging.warning("Marked %d studio operations left running by a stopped process as interrupted", len(changed))
    except Exception:
        logging.error("Studio operation check at startup failed")

    def respond(payload, code):
        response = jsonify(payload)
        response.status_code = code
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.before_request
    def accept_studio_operation():
        if request.method != "POST" or request.environ.get(REPLAY_KEY):
            return None
        asynchronous = request.headers.get(ASYNC_HEADER) == "1"
        kind, parts = match(request.path)
        if not kind or (not asynchronous and kind != "variant"):
            return None
        # ログインと素材画面の確認に通らない要求は受け付けない（今までどおりの 401・403 をその場で返す）
        if module.APP_PASSWORD and not session.get("authenticated"):
            return None
        if kind == "variant":
            import secrets
            expected = session.get("material_csrf", "")
            if not expected or not secrets.compare_digest(expected, request.headers.get("X-Material-CSRF", "")):
                return None
        if not asynchronous:
            # Direct imports and reuse also need space. Keep the same request
            # in its original route. It returns completed duplicates before
            # its own space check. Never replace that response with a 507.
            if store.storage_status(module.OUTPUT_ROOT)["level"] == "full":
                _recover_before_accept(module)
            return None
        accepted = start(module, request, kind, parts)
        return respond(*accepted) if accepted else None

    @app.route("/api/operations/<op_id>")
    @module.login_required
    def studio_operation_status(op_id):
        return respond(*status(module, op_id))
