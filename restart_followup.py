"""再起動で止まった回の後始末（2026-12-23 [studio-brushup-20261223]）。

本番は1台・1プロセスで、更新は生成の合間にだけ入る。それでもメモリ不足や Render 側の都合で再起動すると、
作りかけの回は「中断」になる。以前はそのまま誰にも知らされず、12/11 は44分気づかれなかった。

起動して落ち着いてから（START_DELAY）、次の2つをする。
1. 再起動で止まった回を、続きから自動で作る。画面の「残りの生成を再開」と同じ処理なので、できている画像は
   作り直さない。1回の回につき1度だけ。もう一度止まったら人が再開する（同じ所で落ち続けないため）。
2. 自動で再開できなかった回だけを、チャンネルの Chatwork の部屋へ1通で知らせる（鍵が無ければログに残すだけ）。

止める指示を出していた回・止まってから時間のたった回・空き容量の足りない時は、自動で始めない。
環境変数 AUTO_RESUME_INTERRUPTED=0 で、自動の再開だけを止められる（知らせは残る）。
"""
from contextlib import nullcontext
from datetime import datetime
import logging
import os
import threading
import time

import channel_diagrams
import job_recovery
import material_store as store

START_DELAY = 60             # 起動してから始めるまで（秒）。健康確認が通り、最初の読み込みが落ち着くのを待つ
WAIT_FOR_INTAKE = 30         # 更新の準備中・移行の確認中なら、この間隔で待つ（秒）
MAX_WAIT = 30 * 60           # それでも空かなければ、自動の再開はあきらめて知らせだけ送る（秒）
RESUME_MAX_AGE = 3 * 3600    # 止まる前の最後の記録がこれより古い回は、自動で始めない（秒）
NOTICE_MAX_AGE = 12 * 3600   # これより前に止まった回は、知らせもしない（秒）
STOPPED_DAYS = 3             # ホームに「止まったままの回」として出す日数
STOPPED_CACHE = 60           # ホームの表示は5秒ごと。回の記録を読み直すのは60秒に1回
STOPPED = ("error", "failed", "interrupted")
_cache = {"at": 0.0, "key": None, "rows": []}
_cache_lock = threading.Lock()


def _seconds_ago(value, clock=time.time):
    """記録の時刻が今から何秒前か。読めなければ None。時差の無い記録は、サーバーの時刻として読む。"""
    try:
        return clock() - datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _folders(module, seconds, clock=time.time):
    """この秒数の間に記録（job.json）が動いた回のフォルダ。古い回は中身を読まずに飛ばす。"""
    if not module.OUTPUT_DIR.is_dir():
        return
    for folder in sorted(module.OUTPUT_DIR.iterdir()):
        if (folder.is_symlink() or not store.ID.fullmatch(folder.name) or folder.name.startswith("scene_fix_")):
            continue
        try:
            if clock() - (folder / "job.json").stat().st_mtime <= seconds:
                yield folder
        except OSError:
            continue  # 回のフォルダではない、または削除された


def _state(folder):
    try:
        state = store.read(folder / "job.json", {})
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _title(module, folder, state):
    if not (state.get("title") or state.get("title_override")):
        try:
            context = store.read(folder / "material_context.json", {})
        except (OSError, ValueError):
            context = {}
        state = dict(state, title=context.get("title") if isinstance(context, dict) else "")
    return module._shown_title(state, folder.name)


def just_stopped(module, clock=time.time):
    """この再起動で止まり、まだ後始末をしていない回（作っていた回が先、次に順番待ちだった回）。"""
    found = []
    for folder in _folders(module, NOTICE_MAX_AGE, clock):
        state = _state(folder)
        if (state.get("status") != "interrupted" or state.get("recovery_reason") != "worker_restarted"
                or state.get("restart_followed_up")):
            continue
        age = _seconds_ago(state.get("updated_at"), clock)
        if age is None or age > NOTICE_MAX_AGE:
            continue  # この仕組みが入る前に止まった回は、今さら知らせない
        found.append((state.get("recovery_previous_status") != "running", state.get("recovery_last_update") or "",
                      folder.name, state))
    return [(name, state) for _, _, name, state in sorted(found, key=lambda item: item[:3])]


def may_resume(module, state, clock=time.time, *, recover=False):
    """自動で続きを始めてよいか。だめな時は、人に見せる理由を返す（よければ空文字）。"""
    if os.environ.get("AUTO_RESUME_INTERRUPTED", "1").strip().lower() in ("0", "off", "false", "no"):
        return "自動の再開は止めてあります"
    if state.get("auto_resumed_at"):
        return "自動で続きを始めた後に、もう一度止まりました"
    age = _seconds_ago(state.get("recovery_last_update"), clock)
    if age is None or age > RESUME_MAX_AGE:
        return "止まってから時間がたっています"
    if recover:
        # 画面の読取では走らせない。更新保護を確保した再開時、発注する前にだけ空きを戻す。
        import studio_operations
        if not studio_operations.ready_after_pressure(module):
            return "保存先の空き容量が足りません"
    elif store.storage_status(module.OUTPUT_ROOT)["level"] in ("full", "unknown"):
        return "保存先の空き容量が足りません"
    return ""


def coming_soon(module, state, clock=time.time):
    """この後、自動で続きが始まる回か（進捗の画面に「まもなく自動で始めます」と出すため）。"""
    return (state.get("status") == "interrupted" and state.get("recovery_reason") == "worker_restarted"
            and not state.get("restart_followed_up") and not state.get("cancel_requested_at")
            and not may_resume(module, state, clock))


def _wait_until_started(module, job_id, sleep):
    """列に並んだのを確かめてから次を始める（順番待ちの順番を変えないため）。"""
    for _ in range(40):
        with module._QUEUE_LOCK:
            if job_id in module._QUEUE or module._RUNNING.get("job_id") == job_id:
                return
        sleep(0.1)


def _wait_for_redraw(module, job_id, sleep):
    """その回の画像を1枚だけ直している人がいれば、終わるまで待つ（最長5分。過ぎたら再開の側が断る）。"""
    for _ in range(60):
        if not module._being_redrawn(job_id):
            return
        sleep(5)


def _go_on(module, job_id, state, stamp, resume, sleep, clock):
    """1つの回の続きを始める。戻り値は、始めなかった理由（始めたら空文字）。"""
    why = may_resume(module, state, clock, recover=True) if resume else "更新の準備が続いています"
    if why:
        return why
    _wait_for_redraw(module, job_id, sleep)
    # 作っていた回にだけ印を付ける。順番待ちだった回は落ちた原因ではないので、次に止まった時もまた続ける
    mark = {"auto_resumed_at": stamp} if state.get("recovery_previous_status") == "running" else {}
    why, _ = module._resume_job(
        job_id, "サーバーの再起動で止まったため、続きを自動で始めました（できている画像は使い回します）",
        only={"interrupted"}, automatic_source=state, restart_followed_up=stamp, **mark)
    return why or ""


def same_interruption(state, source):
    return (state.get("status") == "interrupted" and state.get("recovery_reason") == "worker_restarted"
            and not state.get("restart_followed_up") and all(
                state.get(key) == source.get(key) for key in (
                    "recovery_last_update", "recovery_previous_status", "updated_at",
                    "cancel_requested_at", "auto_resumed_at")))


def follow_up(module, sleep=time.sleep, clock=time.time, resume=True):
    """この再起動で止まった回を再確認し、再開できない回だけをまとめて知らせる。"""
    rooms, done = {}, []
    for job_id, state in just_stopped(module, clock):
        stamp = datetime.now().isoformat(timespec="microseconds")
        try:
            folder = module.OUTPUT_DIR / job_id
            why = "再開の準備中に作業の状態が変わりました"
            if (not state.get("cancel_requested_at") and folder.is_dir()
                    and same_interruption(module._get_job_state(job_id), state)):
                why = _go_on(module, job_id, state, stamp, resume, sleep, clock)
            if why:
                with module._RESUME_LOCK:
                    current = module._get_job_state(job_id)
                    if not folder.is_dir() or current.get("status") != "interrupted":
                        continue  # 消した、人が再開した、完了した
                    # 自分で付けた印の直後にスレッド起動が失敗した場合は知らせる。
                    mark = current.get("restart_followed_up")
                    if (mark and mark != stamp) or current.get("recovery_reason") != "worker_restarted":
                        continue
                    if current.get("cancel_requested_at"):
                        module._finish_cancelled_job(folder, job_id)
                        module._set_job_state(job_id, restart_followed_up=stamp)
                        done.append((job_id, "cancelled"))
                        continue
                    # 待つ間に変わった回は新しい記録から通知先を決める。画像・完了履歴には触らない。
                    if not mark and not same_interruption(current, state):
                        why = "再開の準備中に作業の状態が変わりました"
                    elif not mark and module._back_to_finished(job_id, f"残りの絵は、自動では描きませんでした（{why}）。"):
                        current = dict(current, finished=True)
                    state = current
                    if not mark:
                        module._set_job_state(job_id, restart_followed_up=stamp)
        except Exception as exc:
            # 1つの回の記録が壊れていても、ほかの回の再開と知らせは続ける
            logging.warning("Could not follow up a stopped job: %s", type(exc).__name__)
            why = "この回の記録を読めませんでした"
        if why:
            module._add_log(job_id, "system", f"自動では続きを始めませんでした（{why}）。" + (
                "完成した回のままです" if state.get("finished") else "「残りの生成を再開」から続けられます"))
        else:
            _wait_until_started(module, job_id, sleep)
        done.append((job_id, why or "resumed"))
        if not why or channel_diagrams.trial(state):
            continue  # 人の操作が不要な自動再開と試しの図解は、部屋へ知らせない
        room = module._notice_room(state)
        rooms.setdefault(room, []).append((job_id, state, why))
    for room, jobs in rooms.items():
        _notify(module, room, jobs, sleep)
    return done


def message(module, jobs):
    title = "サーバーの再起動で、作りかけの回が止まりました" if any(why for _, _, why in jobs) else \
        "サーバーの再起動で止まった回を、続きから作っています"
    lines = [f"[info][title]🤖 素材スタジオ：{title}[/title]"]
    for job_id, state, why in jobs:
        who = f"（{state['creator']}さん）" if state.get("creator") else ""
        lines.append(f"・「{_title(module, module.OUTPUT_DIR / job_id, state)}」{who}")
        lines.append("　できている画像を残して、続きを自動で始めました。操作は要りません。" if not why else
                     f"　完成した回のままです。描けなかった絵は、まだ描いていません（{why}）。" if state.get("finished") else
                     f"　止まったままです（{why}）。画面の「残りの生成を再開」から続きを作れます。")
        lines.append(f"　{module.PUBLIC_BASE_URL}/progress/{job_id}")
    return "\n".join(lines) + "[/info]"


def _notify(module, room, jobs, sleep):
    body = message(module, jobs)
    for wait in (0, 30, 120):
        if wait:
            sleep(wait)
        try:
            if module._post_notice(room, body, "再起動で止まった回"):
                return True
            return False  # 鍵か部屋が無い。待っても変わらない（理由は _post_notice がログに残す）
        except Exception as exc:
            logging.warning("Could not send the restart notice: %s", type(exc).__name__)
    return False


def start(module, read_only):
    """本番のプロセスが最初の要求を受けた時に1度だけ呼ぶ（migration_entry.WorkerRuntime）。"""
    started = time.time()

    def run():
        try:
            time.sleep(START_DELAY)
            waited = 0
            while read_only() and waited < MAX_WAIT:
                time.sleep(WAIT_FOR_INTAKE)
                waited += WAIT_FOR_INTAKE
            if read_only():
                return
            try:
                cleared = job_recovery.clear_leftovers(module.OUTPUT_DIR, started)
                if cleared:
                    print(f"[restart-followup] leftovers={cleared}", flush=True)
            except Exception as exc:  # 片付けられなくても、止まった回の続きと知らせへ進む
                logging.warning("Could not clear leftovers: %s", type(exc).__name__)
            if not just_stopped(module):
                return
            guard = getattr(module, "_deploy_guard", None)
            while read_only() or (guard is not None and not guard.intake_open()):
                if waited >= MAX_WAIT:
                    break
                time.sleep(WAIT_FOR_INTAKE)
                waited += WAIT_FOR_INTAKE
            if read_only():
                return
            with guard.hold() if guard is not None else nullcontext(True) as may_start:
                result = follow_up(module, resume=may_start)
            print("[restart-followup] " + " ".join(f"{job}={'resumed' if what == 'resumed' else 'stopped'}"
                                                   for job, what in result), flush=True)
        except Exception as exc:
            logging.error("The follow-up of interrupted jobs failed: %s", type(exc).__name__)
    thread = threading.Thread(target=run, name="studio-restart-followup", daemon=True)
    thread.start()
    return thread


def stopped_jobs(module, clock=time.time, visible=lambda job_id: True):
    """ホームに出す「途中で止まったままの回」（新しい順）。人が止めた回・完成した回・直しただけの回は入らない。
    visible は、開いている人に見せてよい回か（5件に絞る前に確かめる）。"""
    with _cache_lock:
        key = str(module.OUTPUT_DIR)
        if _cache["key"] != key or not 0 <= clock() - _cache["at"] < STOPPED_CACHE:
            rows = []
            for folder in _folders(module, STOPPED_DAYS * 86400, clock):
                state = _state(folder)
                age = _seconds_ago(state.get("updated_at"), clock)
                if (state.get("status") in STOPPED and not channel_diagrams.trial(state)
                        and age is not None and age <= STOPPED_DAYS * 86400
                        and not (folder / "manifest.json").exists() and (folder / "manuscript.txt").is_file()):
                    channel = module.get_channel(state.get("channel_id", "")) or {}
                    rows.append({"id": folder.name, "title": _title(module, folder, state), "creator": state.get("creator", ""),
                                 "channel": channel.get("name", ""), "message": str(state.get("message") or "")[:200],
                                 "stopped_at": state.get("updated_at", "")})
            rows.sort(key=lambda row: row["stopped_at"], reverse=True)
            _cache.update(at=clock(), key=key, rows=rows)
        rows = list(_cache["rows"])
    # 控えを作った後に再開・削除された回は出さない
    return [row for row in rows if module._get_job_state(row["id"]).get("status") in STOPPED and visible(row["id"])][:5]
