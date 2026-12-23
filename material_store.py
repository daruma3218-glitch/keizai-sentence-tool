"""Versioned materials shared by the studio, editing and project tracking.

Existing pipeline files are inputs, never rewritten by this module.
The serving application currently uses one worker; locks cover its threads.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image
from json_storage import read as _read_json, save
from image_files import NO_SPACE
from safe_images import open_image

VERSION = "2026-11-20.1"
LOCK = threading.RLock()
CHANNELS = {
    "otona": {"id": "otona", "source_id": "otona", "name": "大人の学び直しTV", "color": "#305a75",
               "mark": "学", "logo": "channel-logos/otona-suasi.jpg", "logo_alt": "すあし社長のイラスト", "default_mode": "sentence", "description": "仕組み説明の素材を少数試作。必要な場面の原稿を入れ、採用するものを選びます。"},
    "russia": {"id": "russia", "source_id": "roshia", "name": "ロシア解体新書", "color": "#a32b35",
               "mark": "ろ", "logo": "channel-logos/roshia.png", "default_mode": "diagram", "description": "図解を作り、候補を選ぶ。原稿に沿った制作も選べます。"},
    "economy": {"id": "economy", "source_id": "keizai", "name": "日本カラクリ経済学", "color": "#28785c",
                "mark": "経", "logo": "channel-logos/keizai.png", "default_mode": "sentence", "description": "先生の世界観を保ち、原稿に沿って素材をそろえます。"},
    "china": {"id": "china", "source_id": "china", "name": "中国チャンネル", "color": "#227887",
              "mark": "中", "default_mode": "sentence", "description": "これからの制作に。画風と生成設定を準備してから始めます。"},
    "success": {"id": "success", "source_id": "seikou", "name": "成功の法則", "color": "#b86429",
                "mark": "成", "default_mode": "sentence", "description": "チャンネルの設定を使い、場面と素材をまとめて管理します。"},
}
ALIASES = {v["source_id"]: k for k, v in CHANNELS.items()}
ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}$")
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}

# Keep space for the library, comments and operation receipts, even while an
# upload (20 MiB limit) and its verified snapshot coexist.
MIN_VARIANT_FREE = 64 * 1024 * 1024
CAPACITY_ERROR = {"ok": False, "code": "material_storage_full",
                  "error": "サーバーの空き容量が不足しています。管理者に連絡し、空きが戻ってからもう一度操作してください。"}


def storage_status(root):
    try:
        usage = shutil.disk_usage(root)
    except OSError:
        return {"level": "unknown", "message": "サーバーの空き容量を確認できません。時間をおいて再読み込みしてください。"}
    if usage.free < MIN_VARIANT_FREE:
        return {"level": "full", "message": "空き容量が少ないため、候補の追加・手直しを一時停止しています。管理者にお知らせください。"}
    if usage.free <= min(usage.total // 5, 2_000_000_000):
        remaining = f"{usage.free / 1e9:.2f} GB" if usage.free >= 1e9 else f"{usage.free // 1_000_000} MB"
        return {"level": "low", "message": f"サーバーの空き容量が残り約{remaining}です。作業は続けられます。管理者にお知らせください。"}
    return {"level": "ok", "message": ""}


def storage_space(root):
    """保存先の空きの数だけ。外の見張りが、いっぱいになって止まる前に知らせるために読む。"""
    try:
        usage = shutil.disk_usage(root)
    except OSError:
        return None
    return {"free_bytes": usage.free, "total_bytes": usage.total, "stops_below_bytes": MIN_VARIANT_FREE}


def now():
    return datetime.now(timezone.utc).isoformat()


def channel(value):
    key = ALIASES.get(value, value)
    if key not in CHANNELS:
        raise ValueError("チャンネルを選び直してください")
    return CHANNELS[key]


def read(path, default=None):
    try:
        return _read_json(path)
    except FileNotFoundError:
        return copy.deepcopy(default)
    except json.JSONDecodeError:
        raise ValueError("制作データの更新中です。少し待って読み込み直してください")


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


_DIGESTS = OrderedDict()  # (場所, inode, 大きさ, 更新時刻) → 中身の印。このプロセスの間だけ覚える
_DIGESTS_LOCK = threading.Lock()
_DIGESTS_MAX = 8000


def known_digest(path):
    """中身の印（SHA-256）。前に読んだ時から大きさも更新時刻も変わっていなければ、読み直さない。

    採用の画面を開くたびに最初の絵を全部（140枚・約170MB）読み直し、その間は全員の採用が待たされていた（2026-12-23）。
    """
    stat = Path(path).stat()
    key = (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns)
    with _DIGESTS_LOCK:
        if key in _DIGESTS:
            _DIGESTS.move_to_end(key)
            return _DIGESTS[key]
    value = digest(path)
    with _DIGESTS_LOCK:
        _DIGESTS[key] = value
        while len(_DIGESTS) > _DIGESTS_MAX:
            _DIGESTS.popitem(last=False)
    return value


def safe_path(root, relative):
    root = Path(root).resolve()
    raw = Path(str(relative))
    if raw.is_absolute() or ".." in raw.parts or "\\" in str(relative) or ":" in str(relative):
        raise ValueError("素材の場所が不正です")
    path = (root / raw).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("素材の場所が不正です")
    return path


def project_file(output_root, project_id):
    if not ID.fullmatch(str(project_id or "")):
        raise ValueError("案件番号が不正です")
    return Path(output_root) / "material_projects" / (project_id + ".json")


def get_project(output_root, project_id):
    result = read(project_file(output_root, project_id))
    if not result:
        raise ValueError("案件が見つかりません")
    return result


def card_url(trello_url):
    trello_url = str(trello_url or "").strip()
    if trello_url:
        u = urlparse(trello_url)
        match = re.fullmatch(r"/c/([A-Za-z0-9]{8})(?:/[^/?#]*)?/?", u.path)
        if u.scheme != "https" or u.netloc != "trello.com" or not match:
            raise ValueError("TrelloカードのURLを確認してください")
        trello_url = "https://trello.com/c/" + match[1]
    return trello_url


def create_project(output_root, channel_id, title, defaults, trello_url=""):
    ch = channel(channel_id)
    title = str(title).strip()[:160]
    if not title:
        raise ValueError("動画のタイトルを入力してください")
    trello_url = card_url(trello_url)
    project_id = ("trello-" + trello_url.rsplit("/", 1)[1]) if trello_url else "ms-" + uuid.uuid4().hex
    with LOCK:
        path = project_file(output_root, project_id)
        existing = read(path)
        if existing:
            if existing["channel_id"] != ch["id"]:
                raise ValueError("このTrelloカードは別チャンネルの案件です")
            return existing
        profile = copy.deepcopy(defaults)
        profile["coverage_mode"] = "scene"
        profile_hash = hashlib.sha256(json.dumps(profile, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        result = {"schema_version": 1, "project_id": project_id, "channel_id": ch["id"],
                  "source_channel_id": ch["source_id"], "title": title, "trello_url": trello_url,
                  "profile_version": VERSION, "profile_sha256": profile_hash, "profile": profile,
                  "created_at": now(), "jobs": []}
        save(path, result)
        return result


def jobs_left(output_root, jobs):
    """案件の回のうち、制作データが残っているもの（倉庫へ移して一覧から隠した回も含む）。"""
    return [j for j in jobs if isinstance(j, str) and ID.fullmatch(j) and (Path(output_root) / "output" / j).exists()]


def remove_project(output_root, project_id):
    """制作した回が残っていない案件だけを消す。題名と設定は removed/ に控える（元の場所へ戻せば復活する）。"""
    with LOCK:
        project = get_project(output_root, project_id)
        if jobs_left(output_root, project["jobs"]):
            raise ValueError("この案件には制作した回が残っているため、削除できません。画面を再読み込みしてください")
        path = project_file(output_root, project_id)
        kept = path.parent / "removed" / path.name
        kept.parent.mkdir(exist_ok=True)
        path.replace(kept)
        return project


def bind_job(output_root, job_dir, project):
    with LOCK:
        latest = get_project(output_root, project["project_id"])
        if Path(job_dir).name not in latest["jobs"]:
            latest["jobs"].append(Path(job_dir).name)
        save(project_file(output_root, latest["project_id"]), latest)
        context = {k: v for k, v in latest.items() if k != "jobs"}
        context.update(tool="material-studio", source_tool="sentence", job_id=Path(job_dir).name)
        save(Path(job_dir) / "material_context.json", context)
        return context


def source_rows(job_dir):
    data = read(Path(job_dir) / "rows_progress.json", {}) or {}
    rows = data.get("rows") or (read(Path(job_dir) / "manifest.json", {}) or {}).get("rows", [])
    return sorted(rows, key=lambda r: int(r.get("no") or 0))


def display_mode(row, lib):
    return lib["display"].get(str(row["no"]), row.get("display") or ("none" if row.get("route") == "skip" else "image"))


def load_library(job_dir):
    library = read(Path(job_dir) / "material_library.json",
                {"schema_version": 1, "revision": 0, "candidates": {}, "selections": {},
                 "display": {}, "flags": {}, "history": [], "requests": {}})
    # Migrate on the next write. Candidate work must not invalidate a selection
    # the user is making while generation runs in the background.
    library.setdefault("selection_revision", library["revision"])
    library.setdefault("hidden_candidates", {})
    library.setdefault("edit_notes", {})
    library.setdefault("scene_edit_notes", {})
    library.setdefault("additional_selections", {})
    library.setdefault("scene_citations", {})
    return library


def commit_library(job_dir, library, action, detail=None):
    library["revision"] += 1
    library["updated_at"] = now()
    library["history"].append({"at": now(), "revision": library["revision"],
                               "action": action, **(detail or {})})
    save(Path(job_dir) / "material_library.json", library)


def snapshot(job_dir, library, no, path, label, metadata=None):
    path = Path(path)
    if path.suffix.lower() not in EXTENSIONS or not path.is_file():
        raise ValueError("画像が見つかりません")
    try:
        with open_image(path) as image:
            presenter_raw = image.info.get("studio_suasi_presenter")
            image.verify()
    except (OSError, SyntaxError):
        raise ValueError("画像を読み込めません。生成中の場合は少し待って読み込み直してください")
    checksum = digest(path)
    blob = Path(job_dir) / "material_assets" / (checksum + path.suffix.lower())
    blob.parent.mkdir(exist_ok=True)
    if not blob.exists():
        temp = blob.with_name(uuid.uuid4().hex + ".tmp")
        try:
            shutil.copyfile(path, temp)
            if digest(temp) != checksum:
                raise ValueError("画像が更新中です。少し待って読み込み直してください")
            temp.replace(blob)
        finally:
            temp.unlink(missing_ok=True)
    metadata = dict(metadata or {})
    if presenter_raw and not metadata.get("presenter"):
        from suasi_presenter import read_recipe
        try:
            metadata["presenter"] = read_recipe(path.read_bytes())
        except ValueError:
            pass  # Imported files need not contain a valid studio recipe.
    entry = {"id": str(no) + "-" + checksum, "sha256": checksum,
             "filename": blob.relative_to(job_dir).as_posix(), "label": label,
             "created_at": now(), **metadata}
    if metadata.get("origin") == "upload":
        # Even when an upload matches an existing AI candidate, protect its original.
        kept = library.setdefault("protected_uploads", [])
        if entry["filename"] not in kept:
            kept.append(entry["filename"])
    variants = library["candidates"].setdefault(str(no), [])
    previous = next((v for v in variants if v["id"] == entry["id"]), None)
    if not previous:
        variants.append(entry)
    return previous or entry


def _already_added(job_dir, library, no, path):
    """同じ中身の絵が、もうこの場面の候補にあるか（あれば、開いて検査し直さない）。"""
    listed = library["candidates"].get(str(no))
    if not listed:
        return False
    entry = str(no) + "-" + known_digest(path)
    return any(c["id"] == entry and (Path(job_dir) / c["filename"]).is_file() for c in listed)


def sync_originals(job_dir, library, unreadable=None):
    """最初に作った絵を候補へ取り込む。unreadable（リスト）を渡すと、読めない絵は場面の番号を入れて次へ進む。

    以前は1枚読めないだけで取り込み全体が失敗し、どの場面かも分からなかった（2026-12-23）。
    """
    added = 0
    for row in source_rows(job_dir):
        no = str(row["no"])
        before = len(library["candidates"].get(no, []))
        for filename, label, metadata in _originals(row):
            try:
                path = safe_path(Path(job_dir) / "images", filename)
                if path.is_file() and not _already_added(job_dir, library, no, path):
                    snapshot(job_dir, library, no, path, label, metadata)
            except (OSError, ValueError):
                if unreadable is None:
                    raise
                if no not in unreadable:
                    unreadable.append(no)  # 2案のうち1枚が読めなくても、もう1枚は取り込む
        added += len(library["candidates"].get(no, [])) - before
    return added


def _originals(row):
    """その場面のために最初に作った絵。(ファイル名, 候補の名前, 記録) を順に返す。"""
    variants = row.get("diagram_variants") or []
    for i, variant in enumerate(variants, 1):
        yield variant["filename"], f"{variant['label']}・第{i}案", {"route": variant["route"]}
    filename = row.get("filename") or row.get("web_local_file")
    listed = any(v["filename"] == row.get("filename") for v in variants)
    if filename and not (row.get("filename") and listed):
        yield filename, "生成した素材", {k: row.get(k, "") for k in ("web_source_url", "license", "attribution", "route")}


def edit_steps(library, no, picked):
    """文章での手直しを重ねた候補の、最初の絵と、そこからの指示（古い順）。1回も直していなければ指示は空。

    手直しは絵全体を描き直すので、直した絵をまた直すと色が少しずつずれる（12/20 制作担当からの報告）。
    最初の絵に、これまでの指示をまとめて1回で頼み直せるようにする。
    途中に、指示だけでは作り直せない直し（左右反転・文字の直し・囲んだ部分・写真の加工・組み合わせ）があれば None。
    """
    by_id = {c["id"]: c for c in library["candidates"].get(str(no), [])}
    notes, steps, seen = library.get("production_instructions") or {}, [], set()
    while picked.get("parent_id") in by_id:
        kind = (library["requests"].get(picked.get("request_id")) or {}).get("kind")
        if kind == "generate":
            break  # 種類を変えて新しく描いた絵。ここが最初の版
        note = notes.get(picked.get("request_id")) or {}
        if (kind not in {"edit", "auto_fix"} or picked["id"] in seen or picked.get("photo_edit") or picked.get("combined_with")
                or note.get("scope", "whole") != "whole" or note.get("source") != picked["parent_id"] or not note.get("effective")):
            return None
        seen.add(picked["id"])
        steps[:0] = note.get("steps") or [note["effective"]]
        picked = by_id[picked["parent_id"]]
    return picked, steps


def candidate(library, no, candidate_id):
    found = next((v for v in library["candidates"].get(str(no), []) if v["id"] == candidate_id), None)
    if not found:
        raise ValueError("この場面の候補が見つかりません")
    return found


def visible_candidates(library, no):
    return [item for item in library["candidates"].get(str(no), [])
            if not library.get("hidden_candidates", {}).get(item["id"])]


def selected_ids(library, no):
    """First image stays readable by older clients. The tail follows playback order."""
    key = str(no)
    first = library["selections"].get(key)
    return [first, *library.get("additional_selections", {}).get(key, [])] if first else []


def image_number(no, index):
    return no if index == 0 else f"{no}-{index + 1}"


def adopted_filename(number, path, selected_count):
    """採用した画像は、全チャンネルで場面の番号を名前にする（場面12なら 12.png、2枚目は 12-2.png）。
    12/11 さゆみさん「「採用した画像を書き出す」でDLした画像にセンテンスナンバーが振られていない…対応するシーンの番号を振って」。
    それまではロシアだけで、ほかのチャンネルの1枚だけの場面は material_assets/<SHA-256>.png のままだった。
    書き出しは押した時に採用の記録から作るので、前からある案件も、もう一度書き出せば番号つきになる。"""
    if selected_count >= 1:
        return f"{number}{path.suffix.lower()}"
    return ""


def set_selection(lib, no, ids):
    if ids:
        lib["selections"][no] = ids[0]
    else:
        lib["selections"].pop(no, None)
    if len(ids) > 1:
        lib["additional_selections"][no] = ids[1:]
    else:
        lib["additional_selections"].pop(no, None)


def change_image_order(lib, no, action, cid, replace_id=None):
    ids = selected_ids(lib, no)
    picked = candidate(lib, no, cid)
    if lib["hidden_candidates"].get(picked["id"]):
        raise ValueError("非表示の候補です。候補に戻してから採用してください")
    if action == "select":
        if cid not in ids:
            # 文字を直した案は、2枚目以降でも元の画像があった位置と入れ替える
            at = ids.index(replace_id) if replace_id in ids else 0
            ids[at:at + 1] = [cid]
    elif action == "append":
        ids.append(cid)  # Duplicate requests were handled before creating an undo point.
    else:
        if cid not in ids:
            raise ValueError("採用中の画像を選んでください")
        index = ids.index(cid)
        target = index + (-1 if action == "earlier" else 1)
        if not 0 <= target < len(ids):
            raise ValueError("この位置には移動できません")
        ids[index], ids[target] = ids[target], ids[index]
    if action == "select" or not lib["selections"].get(no) or lib["display"].get(no) in {"hold", "none"}:
        lib["display"][no] = "image"
    set_selection(lib, no, ids)


def selection_change(job_dir, body):
    with LOCK:
        lib = load_library(job_dir)
        revision_key = "selection_revision" if "selection_revision" in body else "revision"
        if int(body.get(revision_key, -1)) != lib[revision_key]:
            raise ValueError("別の操作で更新されています。読み込み直してください")
        no = str(body.get("no"))
        if not any(str(r.get("no")) == no for r in source_rows(job_dir)):
            raise ValueError("場面が見つかりません")
        action = body.get("action")
        if action in {"select", "append", "earlier", "later"}:
            if action == "append" and body.get("candidate_id") in selected_ids(lib, no):
                return lib
            change_image_order(lib, no, action, body.get("candidate_id"), body.get("replace_id"))
        elif action in {"hide", "restore"}:
            picked = candidate(lib, no, body.get("candidate_id"))
            if action == "hide":
                if picked["id"] in selected_ids(lib, no):
                    raise ValueError("採用中の画像です。採用を解除するか、別の候補を採用してから非表示にしてください")
                lib["hidden_candidates"][picked["id"]] = True
            else:
                lib["hidden_candidates"].pop(picked["id"], None)
        elif action == "clear":
            ids = selected_ids(lib, no)
            cid = body.get("candidate_id") or lib["selections"].get(no)
            if cid and cid not in ids:
                raise ValueError("採用中の画像を選んでください")
            set_selection(lib, no, [item for item in ids if item != cid])
        elif action == "flag":
            lib["flags"][no] = str(body.get("note") or "要修正")[:500]
        elif action == "unflag":
            lib["flags"].pop(no, None)
        elif action == "image":
            lib["display"][no] = "image"
        elif action in {"hold", "none"}:
            lib["display"][no] = action
            set_selection(lib, no, [])
        elif action == "undo":
            previous = read(Path(job_dir) / "material_previous.json")
            if not previous or previous.get("after_selection_revision", previous["after_revision"]) != lib["selection_revision"]:
                raise ValueError("戻せる採用・非表示操作がありません")
            for key in ("selections", "display", "flags"):
                lib[key] = previous[key]
            lib["hidden_candidates"] = previous.get("hidden_candidates", {})
            lib["additional_selections"] = previous.get("additional_selections", {})
        else:
            raise ValueError("操作が不正です")
        old = load_library(job_dir)
        save(Path(job_dir) / "material_previous.json",
             {k: old[k] for k in ("selections", "additional_selections", "display", "flags", "hidden_candidates")} |
             {"after_revision": lib["revision"] + 1, "after_selection_revision": lib["selection_revision"] + 1})
        carry_citations(job_dir, lib)
        lib["selection_revision"] += 1
        detail = {"no": no}
        if action in {"hide", "restore"}:
            detail["candidate_id"] = picked["id"]
        elif action in {"select", "append", "earlier", "later", "clear"} and body.get("candidate_id"):
            detail["candidate_id"] = body["candidate_id"]
        commit_library(job_dir, lib, action, detail)
        return lib


EDIT_NOTE_MAX = 2000  # 2026-12-22：出典（動画内の表記＋概要欄）を複数入れても足りるように、1000字から広げた
# 編集指示の中の出典。「出典：」（動画内の表記）と「概要欄：」の2行で1組（2026-12-22 さゆみさん）
CITATION = re.compile(r"^出典：[^\n]+\n概要欄：[^\n]+$", re.M)


def clean_edit_note(value):
    """Directions for the editor, including asset names and source URLs."""
    note = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    note = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", note).strip()
    if len(note) > EDIT_NOTE_MAX:
        raise ValueError(f"編集への指示は{EDIT_NOTE_MAX}字までです")
    return note


class NoteConflict(ValueError):
    """書いている間に、ほかの人が同じ欄を書き換えた。current は今の文。"""

    def __init__(self, current):
        super().__init__("この欄は、書いている間にほかの人が書き換えました。")
        self.current = current


def edit_note_change(job_dir, body):
    """Keep notes for individual images separate from directions for scenes without one.

    before（書き始めた時の文）が送られてきたら、今の文と同じ時だけ保存する。後から届いた方で丸ごと置き換えると、
    先に保存したほかの人の文が消え、履歴にも残らない（2026-12-23）。
    """
    with LOCK:
        lib = load_library(job_dir)
        no = str(body.get("no"))
        if not any(str(r.get("no")) == no for r in source_rows(job_dir)):
            raise ValueError("場面が見つかりません")
        scope = body.get("scope", "image")
        detail = {"no": no}
        if scope == "scene" and not body.get("candidate_id"):
            notes, key = lib["scene_edit_notes"], no
            detail["scope"] = "scene"
        elif scope == "image":
            key = candidate(lib, no, body.get("candidate_id"))["id"]
            notes = lib["edit_notes"]
            detail["candidate_id"] = key
        else:
            raise ValueError("編集への指示の保存先を確認してください")
        note = clean_edit_note(body.get("note"))
        if note == notes.get(key, ""):
            return lib
        if "before" in body and clean_edit_note(body["before"]) != notes.get(key, ""):
            raise NoteConflict(notes.get(key, ""))
        if note:
            notes[key] = note
        else:
            notes.pop(key, None)
        if notes_in_use(job_dir, lib, no, key):
            remember_citations(job_dir, lib, no)
        commit_library(job_dir, lib, "edit_note", detail)
        return lib


def current_notes(lib, no, display):
    """いま書き出しに使う編集指示の置き場。[(辞書, キー)]。画像が2枚以上なら採用の順に並ぶ。"""
    ids = selected_ids(lib, no) if display == "image" else []
    return [(lib["edit_notes"], cid) for cid in ids] or [(lib["scene_edit_notes"], str(no))]


def _displays(job_dir, lib):
    return {str(row["no"]): display_mode(row, lib) for row in source_rows(job_dir)}


def notes_in_use(job_dir, lib, no, key):
    return any(used == key for _, used in current_notes(lib, no, _displays(job_dir, lib)[str(no)]))


def remember_citations(job_dir, lib, no):
    """編集指示に書かれている出典を、場面の記録としても持つ（手で直した・消した後の姿をそのまま正とする）。"""
    found = []
    for notes, key in current_notes(lib, no, _displays(job_dir, lib)[str(no)]):
        found += [block for block in CITATION.findall(notes.get(key, "")) if block not in found]
    if found:
        lib["scene_citations"][str(no)] = found
    else:
        lib["scene_citations"].pop(str(no), None)


def add_citations(notes, key, blocks):
    """今の編集指示は変えず、まだ無い出典だけを後ろに足す。足した数を返す。"""
    current = notes.get(key, "")
    missing = [block for block in dict.fromkeys(blocks) if block not in current]
    if missing:
        notes[key] = clean_edit_note("\n".join([current, *missing]))
    return len(missing)


def carry_citations(job_dir, lib):
    """採用する画像や表示方法を替えても、場面の出典が消えないように移す。

    編集指示は画像ごとの記録なので、手直しした画像に採用を替えると、書いた出典が見えなくなっていた（2026-12-22）。
    移すのは「出典：／概要欄：」の組だけ。画像の URL などの指示は、その画像のものなので動かさない。"""
    if not lib["scene_citations"]:
        return
    displays = _displays(job_dir, lib)
    for no, blocks in lib["scene_citations"].items():
        if no not in displays:
            continue
        used = current_notes(lib, no, displays[no])
        try:
            add_citations(*used[0], [block for block in blocks if not any(block in notes.get(key, "") for notes, key in used)])
        except ValueError:
            continue  # 字数の上限を超える時は移さない。元の画像の編集指示に残っている
        keys = {key for _, key in used}
        for notes, key in [(lib["scene_edit_notes"], no), *((lib["edit_notes"], c["id"]) for c in lib["candidates"].get(no, []))]:
            if key in keys or key not in notes:
                continue
            rest = notes[key]
            for block in blocks:
                rest = rest.replace(block, "")
            rest = re.sub(r"\n{3,}", "\n\n", rest).strip() if rest != notes[key] else rest
            if rest:
                notes[key] = rest
            else:
                notes.pop(key)


def selected_edit_note(lib, no, display="image"):
    chosen = lib["selections"].get(str(no))
    if chosen and display == "image":
        return lib.get("edit_notes", {}).get(chosen, "")
    return lib.get("scene_edit_notes", {}).get(str(no), "")


def selection_hash(job_dir, lib=None):
    """Stable export identity, excluding unused candidates and operation history."""
    lib = lib if lib is not None else load_library(job_dir)
    row_keys = ("no", "chapter_index", "block_index", "sentence", "display", "route", "est_start")
    selected = {no: candidate(lib, no, cid) for no, cid in lib["selections"].items()}
    rows = source_rows(job_dir)
    contents = {"rows": [{k: row.get(k) for k in row_keys} for row in rows],
                "selections": selected, "display": lib["display"], "flags": lib["flags"],
                "source_job_status": (read(Path(job_dir) / "job.json", {}) or {}).get("status", "unknown")}
    notes = {str(row["no"]): note for row in rows
             if (note := selected_edit_note(lib, row["no"], display_mode(row, lib)))}
    if notes:
        # Omit the key when empty to preserve the identity of earlier exports.
        contents["edit_notes"] = notes
    if lib.get("additional_selections"):
        contents["additional_selections"] = {
            no: [(candidate(lib, no, cid), lib["edit_notes"].get(cid, "")) for cid in tail]
            for no, tail in lib["additional_selections"].items() if tail
        }
    return hashlib.sha256(json.dumps(contents, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


CHANGED_IMAGE = "場面 {no} の採用素材の内容が変わっています。この場面で、使う画像をもう一度選んでください"


def handoff_images(job_dir, lib, no, verify=True):
    images = []
    ids = selected_ids(lib, no)
    for index, cid in enumerate(ids):
        asset = dict(candidate(lib, no, cid))
        path = safe_path(job_dir, asset["filename"])
        if not path.is_file() or (verify and digest(path) != asset["sha256"]):
            raise ValueError(CHANGED_IMAGE.format(no=no))
        number = image_number(no, index)
        filename = adopted_filename(number, path, len(ids))
        if filename:
            asset["archive_filename"] = "images/" + filename
        images.append({"number": number, "asset": asset, "edit_note": lib["edit_notes"].get(cid, "")})
    return images


def row_images(row):
    """One editor row per image; keep the handoff JSON grouped by sentence."""
    return row.get("image_sequence") or [
        {"number": row["no"], "asset": row["asset"], "edit_note": row["edit_note"]}]


def check_images(job_dir, data):
    """採用した絵の中身が、採用した時のままかを確かめる（前に読んだ時から変わっていない絵は、読み直さない）。"""
    for row in data["rows"]:
        for item in row_images(row):
            asset = item["asset"]
            if asset and known_digest(safe_path(job_dir, asset["filename"])) != asset["sha256"]:
                raise ValueError(CHANGED_IMAGE.format(no=row["no"]))


def handoff(job_dir, verify=True):
    """編集へ渡す内容。verify=False は中身の照合を省く（件数を見るだけの時・鍵の外で照合する時）。"""
    from material_comments import counts
    context = read(Path(job_dir) / "material_context.json")
    if not context:
        raise ValueError("先にチャンネルと案件をひも付けてください")
    lib = load_library(job_dir)
    state = read(Path(job_dir) / "job.json", {}) or {}
    rows, missing, previous, previous_chapter = [], [], None, None
    for r in source_rows(job_dir):
        if previous_chapter != r.get("chapter_index", 0):
            previous = None
        previous_chapter = r.get("chapter_index", 0)
        no = str(r["no"])
        display = display_mode(r, lib)
        images = handoff_images(job_dir, lib, r["no"], verify) if display == "image" else []
        first = images[0] if images else {}
        if display == "image":
            if not images:
                missing.append({"no": r["no"], "reason": "素材の採用待ち"})
            previous = images[-1]["asset"] if images else None
        elif display == "hold" and previous is None:
            missing.append({"no": r["no"], "reason": "継続する前の素材がありません"})
        elif display == "none":
            previous = None
        elif display not in {"image", "hold", "none"}:
            missing.append({"no": r["no"], "reason": "表示方法を選んでください"})
        if lib["flags"].get(no):
            missing.append({"no": r["no"], "reason": lib["flags"][no]})
        rows.append({"no": r["no"], "chapter_index": r.get("chapter_index", 0),
                     "block_index": r.get("block_index", 0), "sentence": r.get("sentence", ""),
                     "display": display, "asset": first.get("asset"),
                     "edit_note": selected_edit_note(lib, no, display),
                     "hold_asset_id": previous["id"] if display == "hold" and previous else None,
                     "estimated_start": r.get("est_start"), "timing_status": "narration_alignment_required"})
        if len(images) > 1:
            rows[-1]["image_sequence"] = images
    status = state.get("status", "unknown")
    ready = bool(rows) and not missing and status == "completed"
    return {"schema": "material-studio-handoff", "schema_version": 1,
            "context": {k: v for k, v in context.items() if k != "profile"},
            "profile": context["profile"], "material_revision": lib["revision"],
            "selection_hash": selection_hash(job_dir, lib), "review_comments": counts(job_dir),
            "source_job_status": status, "status": "materials_ready" if ready else "selection_pending",
            "ready_for_editing": ready, "missing": missing, "rows": rows, "exported_at": now(),
            "approval": {"video_approved": False, "note": "素材の採用は動画の最終承認とは別"},
            "cost": {"amount": None, "status": "not_measured"},
            "operations": [{"request_id": key, **value} for key, value in lib["requests"].items()]}
