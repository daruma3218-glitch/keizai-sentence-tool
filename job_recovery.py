"""Reconcile abandoned bulk jobs once in the serving worker; never regenerate."""
import os
from pathlib import Path
import re
import shutil
import threading
import time
import uuid

import channel_diagrams
import material_store as store

_OWNER = None
ROWS_MAX_AGE = 86400  # 「生成中」のまま残った場面を直すのは、この秒数の間に記録が動いた回だけ（古い回は中身を読まない）
REDRAW_STOPPED = "サーバーの再起動で、作り直しが途中で止まりました。もう一度「作り直す」を押してください。"


def completed_state(manifest):
    """完成の記録（manifest.json）から作る、回の状態。"""
    failed, simple = manifest.get("failed", 0), manifest.get("simple_prompts", 0)
    # ai_missing：描けなかった画像AIの絵の数。同じ設計のまま、足りない絵だけを後から描ける（ロシアの標準の図解）
    counts = {key: manifest[key] for key in ("images_saved", "images_planned", "ai_missing") if key in manifest}
    if counts:  # 図解モード
        message = (f"図解完了　保存 {manifest['images_saved']} / 予定 {manifest['images_planned']} 枚"
                   + (f"・簡易の指示で描いた絵 {simple} 枚" if simple else ""))
        asked, found = (manifest.get("diagram_options") or {}).get("target_count") or 0, len(manifest.get("rows") or [])
        if channel_diagrams.by_engine(manifest) and found < asked:  # 頼んだ数より少ないことに、画面だけでは気づけない
            message += f"。頼んだ{asked}か所のうち、原稿から選べたのは{found}か所でした"
    else:
        message = (f"完了: 生成 {manifest.get('generated', 0)} / 全 {manifest.get('total_sentences', 0)} 文"
                   + (f"・描けなかった {failed} 枚" if failed else "")
                   + (f"・簡易の指示で描いた絵 {simple} 枚" if simple else ""))
    return dict(status="completed", phase=4, message=message, percent=100, title=manifest.get("title", ""),
                generated=manifest.get("generated", 0), failed=failed, simple_prompts=simple,
                total_sentences=manifest.get("total_sentences", 0), **counts)


def finished_state(folder):
    """完成の記録を書いた直後に落ちた回なら、完成の状態。まだ作りかけの回なら None。

    「中断」にすると、完成の記録があるため再開は断られ、書き出しも「選択中」のまま進めなくなる（2026-12-24）。
    """
    try:
        manifest = store.read(folder / "manifest.json")
    except (OSError, ValueError):
        return None
    return completed_state(manifest) if isinstance(manifest, dict) and manifest.get("completed_at") else None


def settle_rows(folder, will_resume=False, clock=time.time):
    """「生成中」のまま残った場面を直す。戻り値は直した数。

    1枚の作り直しの途中で落ちると、その場面だけ「生成中」の表示が残り、作り直すボタンも出なかった（2026-12-24）。
    元の画像がある場面は元に戻し、無い場面は作り直せる形にする。
    """
    path = folder / "rows_progress.json"
    try:
        if clock() - path.stat().st_mtime > ROWS_MAX_AGE:
            return 0
        saved = store.read(path, {})
        stuck = [row for row in (saved or {}).get("rows") or [] if row.get("status") == "generating"]
        for row in stuck:
            if row.get("filename") and (folder / "images" / str(row["filename"])).is_file():
                row["status"] = "ok"
            elif will_resume:
                row["status"] = "pending"
            else:
                row.update(status="failed", error=REDRAW_STOPPED)
        if stuck:
            store.save(path, saved, indent=None)
        return len(stuck)
    except (OSError, ValueError, AttributeError):
        return 0


# 書きかけのファイルと作業用のフォルダーの名前。この道具が作る形と、全部が一致する物だけ
_LEFT = re.compile(r"\.variant-[a-z0-9_]{8}|\.j[a-z0-9_]{8}"  # 候補づくりの作業場所・記録
                   r"|(\..+\.)?[0-9a-f]{32}\.tmp|\..+\.[a-z0-9_]{8}\.tmp|.+_w\d+\.tmp"  # 画像と採用素材・地図・縮小画像
                   r"|\.(sealed|verified)-[0-9a-f]{32}")  # 同じ中身の画像をまとめる作業


def clear_leftovers(output, before):
    """前のプロセスが途中で落ちて残した、書きかけを消す。戻り値は消した数。

    残ったままだと、控えと「公開から30日の片付け」が書き込み中とみなし、その回をずっと見送る（2026-12-24）。
    before（このプロセスが始まった時刻）より前の物だけを消すので、いま書いている物には触らない。
    """
    cleared = 0
    for job in output.iterdir() if output.is_dir() else ():
        if not store.ID.fullmatch(job.name) or job.is_symlink():
            continue
        for parent, folders, names in os.walk(job):
            left = [name for name in (*folders, *names) if _LEFT.fullmatch(name)]
            folders[:] = [name for name in folders if name not in left]
            for item in (Path(parent, name) for name in left):
                try:
                    seen = item.lstat()
                    # まとめる作業の物は元の画像と同じ更新時刻を持つので、名前を付けた時刻（ctime）でも見る
                    if max(seen.st_mtime, seen.st_ctime) >= before:
                        continue
                    shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink()
                    cleared += 1
                except OSError:  # 消せなくても、起動は続ける
                    continue
    return cleared


def runtime_owner():
    global _OWNER
    pid = os.getpid()
    # Lazy, so Gunicorn preload does not give new workers the parent's identity.
    if _OWNER is None or _OWNER["pid"] != pid:
        _OWNER = {"instance": os.environ.get("RENDER_INSTANCE_ID", "local"), "pid": pid,
                  "nonce": uuid.uuid4().hex}
    return dict(_OWNER)


def owner_alive(owner):
    if not isinstance(owner, dict) or owner.get("instance") != os.environ.get("RENDER_INSTANCE_ID", "local"):
        return False
    pid = owner.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return True
    if pid == os.getpid():
        return owner.get("nonce") == runtime_owner()["nonce"]
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() != 87  # Only invalid PID proves exit.
        try:
            code = ctypes.c_ulong()
            ok = kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
            return not ok or code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)  # POSIX existence check only; never used on Windows.
        return True
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True


class WorkerRecovery:
    def __init__(self, module):
        self.module = module
        self.pid = None
        self.pending = set()
        self.lock = threading.Lock()

    def __call__(self):
        pid = os.getpid()
        with self.lock:
            if self.pid == pid and not self.pending:
                return
            module = self.module
            # Before requests can start/resume work, reconcile only saved jobs
            # that have no owner in this worker. The service uses one worker.
            with module._RESUME_LOCK, module._QUEUE_LOCK, module._jobs_lock:
                owned = set(module._jobs) | set(module._QUEUE) | {module._RUNNING["job_id"]}
                folders = ([module.OUTPUT_DIR / name for name in self.pending] if self.pid == pid else
                           module.OUTPUT_DIR.iterdir() if module.OUTPUT_DIR.is_dir() else [])
                deferred = set()
                for folder in folders:
                    if (not folder.is_dir() or folder.is_symlink() or not store.ID.fullmatch(folder.name)
                            or folder.name in owned or folder.name.startswith("scene_fix_")):
                        continue
                    path = folder / "job.json"
                    try:
                        state = store.read(path, {})
                        if not isinstance(state, dict):
                            continue
                        if state.get("status") not in {"running", "queued"}:
                            # 待っている間に、このプロセスで1枚を作り直し始めた回は、本当に「生成中」
                            if not module._REDRAWING.get(folder.name):
                                settle_rows(folder, will_resume=state.get("status") == "interrupted")
                            continue
                        if owner_alive(state.get("runtime_owner")):
                            deferred.add(folder.name)
                            continue
                        done = finished_state(folder)
                        if done:
                            state.update(done, updated_at=store.now())
                        else:
                            state.pop("restart_followed_up", None)
                            state.update(recovery_previous_status=state["status"], status="interrupted",
                                         recovery_last_update=state.get("updated_at", ""),
                                         recovery_reason="worker_restarted", updated_at=store.now(),
                                         message="サーバーの再起動で中断しました。保存済みの素材を残して再開できます。")
                        store.save(path, state)
                        settle_rows(folder, will_resume=not done)
                    except (OSError, ValueError):
                        # Unknown state is not proof that restarting is safe.
                        # Leave the original for the existing history error display.
                        continue
            self.pid = pid
            self.pending = deferred
