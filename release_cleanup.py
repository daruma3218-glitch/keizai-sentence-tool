"""公開から30日たった回の、作った絵を片付ける。管理者のPCが毎朝1回、署名を付けて頼みに来る。

どの制作がどの動画かは release_match.py が見分ける。公開からも最後の手直しからも30日たった制作だけ、作った絵を消す。
- 残す物：原稿・設定・指示・採用の記録と、スタッフが取り込んだ絵。「この案件の画像を残す」にした案件には触れない。
- 頼み方は2つ。look は調べて一覧を返すだけ。clean は、名前を挙げられた制作だけを、もう一度全部確かめてから片付ける。
- 消す前に、文字の記録を zip に控えて読み返し、消す物の一覧を先に書く。途中で止まっても、次の時に続きから終わる。
記録の形と、片付けた後の見え方（設定・指示の履歴）は production_history.py と同じ。
"""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import threading
import time

import material_comments
import material_routes
import material_store as store
import material_vault as vault
import production_history as history
import release_match as rules
import memory_watch
from deploy_guard import DeployGuard, TERMINAL
from material_space import allocated

STUDIO = "sozai"
RECORDS = ("prompts.json", "manifest.json", "rows_progress.json")
LEAD = rules.DAY  # 絵は公開の1日以上前に作り始める。それより後の物は、公開した原稿を使った試作とみなして残す
WHOLE = 0.7  # 原稿のここまで話されていなければ残す（前編だけが公開された回・大きく書き直した回）
PART = 0.3   # 原稿のここまで話されている動画は、どれも公開から30日待つ
TAKEN_IN = {"upload", "reference", "import"}
TAKEN_IN_LABELS = {"取り込んだ候補", "取り込んだ元画像"}
HINTS = ("headings", "chapter")  # 見出しや章だけで見つけた、確かでない結び付け


def created(d):
    """作り始めた時刻。番号の時計が日本時間でも UTC でも、早く見積もらない方（UTC）で読む。"""
    return datetime.strptime(d.name[:15], "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc).timestamp()


def survey(d):
    """(最後に変わった時刻, そのファイル, 全体の大きさ)。一覧用の縮めた絵（thumbs）は、見ただけで作られるので時刻に数えない。"""
    def failed(exc):
        raise exc

    last, seen, size = (0.0, ""), set(), 0
    for parent, _, names in os.walk(d, onerror=failed):
        for name in names:
            path = Path(parent) / name
            st, key = path.lstat(), path.relative_to(d).as_posix()
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                size += allocated(st)
            if not key.startswith("thumbs/"):
                last = max(last, (st.st_mtime, key))
    return (*last, size)


def freed(d, names):
    """消すと空く大きさ。同じ実体をほかの場所でも使っている絵は、消しても空かないので数えない。"""
    links, total = Counter(), 0
    for name in names:
        st = (d / name).lstat()
        links[st.st_dev, st.st_ino] += 1
        if links[st.st_dev, st.st_ino] == st.st_nlink:
            total += allocated(st)
    return total


def careful(row, videos, text, start, now):
    """見分けた結果に、消した絵は戻せないので、残す側の用心を足す（release_match.py は音声とも共通の見分け方）。"""
    if row["state"] not in ("due", "waiting"):
        return row
    shares = videos.shares(rules.plain(text))
    if any(share >= rules.SAME and video["published"] < start for share, video in shares):
        # 公開した原稿で作った試作。後から総集編や再公開が出ても、その回の制作とはみなさない
        return dict(row, state="made_after")
    if shares[0][0] < WHOLE:
        return dict(row, state="held", why="partial")
    due = max(row["due"], *(video["published"] + rules.WAIT_DAYS * rules.DAY for share, video in shares if share >= PART))
    return dict(row, due=due, state="due" if due <= now else "waiting")


def plan(d, now):
    """(残す文字の記録, 消す絵)。1つでも確かめられなければ history.Hold。"""
    library, kept = history.read(d / "material_library.json", {}), set()
    kept.update(library.get("protected_uploads", []))
    for group in library.get("candidates", {}).values():
        kept.update(item["filename"] for item in group
                    if item.get("origin") in TAKEN_IN or item.get("label") in TAKEN_IN_LABELS)
    text, pictures = history.inventory(d, now - rules.WAIT_DAYS * rules.DAY, kept)
    history.check("manuscript.txt" in text and "job.json" in text and any(name in text for name in RECORDS), "incomplete")
    # 片付けた後に見る画面と同じ読み方で、記録が読めること
    history.check(history.header(d, False) and history.details(d, False), "history")
    return text, pictures


def note(d, row, now):
    """公開日と片付ける日を「設定・指示の履歴」に出す。ほかの照合が別の動画を指していれば、保留にする。"""
    path = history.link_file(d)
    before = history.read(path, {})
    history.check(not before.get("conflict"), "publication_conflict")
    if before and before["source"] not in (*HINTS, "captions") and before["video"] != row["video"]:
        history.write(path, json.dumps(dict(before, conflict=True)).encode())
        raise history.Hold("publication_conflict")
    after = dict(video=row["video"], published=row["published"], channel=row["channel"], card=before.get("card", ""),
                 source="captions", due=datetime.fromtimestamp(row["due"], history.JST).strftime("%Y/%m/%d"))
    if {key: value for key, value in before.items() if key != "checked"} != after:
        history.write(path, json.dumps(dict(after, checked=now)).encode())


class ReleaseCleanup:
    """MigrationGate とログインの外側に置く入口。署名の合う依頼だけを受ける。"""

    def __init__(self, application, module, read_only):
        self.application, self.module, self.read_only = application, module, read_only
        self.turn = threading.Lock()

    def __call__(self, environ, start):
        if environ.get("PATH_INFO") != rules.PATH:
            return self.application(environ, start)
        try:
            rules.check(environ.get("REQUEST_METHOD") == "POST", "method")
            order = rules.receive(environ.get("HTTP_X_RELEASE_PROOF"), environ["wsgi.input"].read, STUDIO)
        except Exception as exc:  # noqa: BLE001
            print(f"[release-cleanup] refused={rules.reason(exc)}", flush=True)
            return DeployGuard.response(start, "403 Forbidden", {"error": "forbidden"})
        if not self.turn.acquire(blocking=False):
            return DeployGuard.response(start, "409 Conflict", {"error": "running"})
        try:
            rows, after = self.run(order)
        except Exception as exc:  # noqa: BLE001
            print(f"[release-cleanup] stopped={rules.reason(exc)}", flush=True)
            return DeployGuard.response(start, "500 Internal Server Error", {"error": rules.reason(exc)})
        finally:
            self.turn.release()
        states = Counter(row["state"] for row in rows)
        print(f"[release-cleanup] mode={order['mode']} more={int(bool(after))} "
              + " ".join(f"{state}={count}" for state, count in sorted(states.items()))
              + f" bytes={sum(row.get('freed', 0) for row in rows)}", flush=True)
        return DeployGuard.response(start, "200 OK", {"rows": rows, "next": after})

    @memory_watch.phase("release.cleanup")
    def run(self, order):
        output = self.module.OUTPUT_DIR
        folders = {d.name: d for d in history.folders(output)}
        videos, wanted = order["videos"], order["jobs"]
        if order["mode"] == "look":
            return rules.walk(folders, lambda job: self.look(folders[job], videos, order["note"]), after=order["after"])

        def clean(job):
            rules.check(job in folders, "unknown")
            return self.clean(folders[job], wanted[job], videos)
        return rules.walk(wanted, clean, after=order["after"])

    def judge(self, d, videos, now):
        if history.retired(d) and history.read(history.marker(d))["state"] == "done":
            return {"state": "cleaned"}
        head = history.header(d, False)
        last, name, size = survey(d)
        row = dict(title=head["title"], channel_id=head["channel"], made=int(created(d)), touched=int(last), last=name, size=size)
        if history.pinned(d):
            return dict(row, state="kept")
        if history.read(d / "job.json", {}).get("status") not in TERMINAL:
            return dict(row, state="busy")
        if not (d / "manuscript.txt").is_file():
            return dict(row, state="no_script")
        text, start = history.manuscript(d), created(d) + LEAD
        return careful({**row, **rules.judge(videos, text, start, last, now)}, videos, text, start, now)

    def look(self, d, videos, remember=False):
        now = int(time.time())
        row = self.judge(d, videos, now)
        if row["state"] not in ("due", "waiting"):
            return row
        try:
            if remember and not self.read_only():
                with history.LOCK:
                    note(d, row, now)
            library = history.read(d / "material_library.json", {})
            row.update(flags=len(library.get("flags", {})), comments=material_comments.counts(d)["open"])
            if row["state"] == "due":
                _, pictures = plan(d, now)
                # 途中で止まった片付けは、絵が残っていなくても挙げて、終わりの記録まで付けてもらう
                row.update(state="due" if pictures or history.retired(d) else "empty", pictures=len(pictures),
                           bytes=freed(d, pictures))
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            row.update(state="held", why=rules.reason(exc))
        return row

    def idle(self, d):
        current = vault.current
        rules.check(current is not None or not os.environ.get("RENDER_SERVICE_ID"), "vault")
        rules.check(not self.read_only() and not (history.archive_dir(d) / "stop").exists()
                    and not history.archive_dir(d).is_symlink(), "protected")
        rules.check(current is None or not (current.state / "stop").exists(), "protected")
        rules.check(current is None or not (current.cold / (d.name + ".json")).exists(), "cold")
        rules.check(not any(key[0] == d.name for key in material_routes.ACTIVE), "busy")

    def clean(self, d, video, videos):
        guard, operations = self.module._deploy_guard, self.module.studio_operations
        # 鍵の順は material_vault.process_history と同じ
        with guard.lock, vault.LOCK, history.LOCK:
            rules.check(guard.intake_open() and not guard._busy(), "busy")
            with operations._LOCK:
                rules.check(not operations._RUNNING and not operations._UNSAVED
                            and store.LOCK.acquire(blocking=False), "busy")
                try:
                    return self._clean(d, video, videos)
                finally:
                    store.LOCK.release()

    def _clean(self, d, video, videos):
        now = int(time.time())
        self.idle(d)
        row = self.judge(d, videos, now)
        if row["state"] != "due":
            return row
        rules.check(row["video"] == video, "changed")
        text, pictures = plan(d, now)
        note(d, row, now)
        marker, copy = history.marker(d), history.archive_dir(d) / (d.name + ".zip")
        history.check(not copy.is_symlink())
        old, current = history.read(marker, {}), vault.current
        if old:
            history.check(old["state"] == "prepared" and old["binding"]["video"] == video and old["text"] == text
                          # 先頭の装置の番号は、再起動で変わりうるので比べない
                          and all(old["files"].get(name, [])[1:] == stamp[1:] for name, stamp in pictures.items()),
                          "changed")
            record = old
        else:
            if not pictures:
                return dict(row, state="empty")
            # 書き出しの控えにある、同じ絵の写しも一緒に消す（残すと、消しても容量が空かない）
            copies = current.pending_media(d, pictures) if current else {}
            payload = history.snapshot(d, text)
            history.check(shutil.disk_usage(d).free > len(payload) + 8_000_000, "space")
            history.write(copy, payload)
            record = dict(state="prepared", text=text, files=pictures, staged=copies, sha=history.digest(payload), mirror="",
                          binding=dict(video=video, published=row["published"], channel=row["channel"], card="",
                                       policy=rules.PURPOSE), at=now)
        saved = copy.read_bytes()
        history.check(history.digest(saved) == record["sha"], "readback")
        history.verify_snapshot(saved, text)
        if not old:
            history.write(marker, json.dumps(record).encode())
        history.check(history.read(marker) == record, "readback")
        if current:
            current.pending_media(d, record["files"], record["staged"])
        space = freed(d, pictures)
        for name, stamp in pictures.items():
            file = d / name
            history.check(file.resolve(strict=True) == file.absolute() and history.stamp(file) == stamp, "changed")
            file.unlink()
        record.update(state="done", count=len(record["files"]))
        del record["files"], record["staged"]
        history.write(marker, json.dumps(record).encode())
        return dict(row, state="cleaned", pictures=record["count"], freed=space)
