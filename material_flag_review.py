"""Explicit review of individual revision notes. A batch and its receipt share one library write."""
from __future__ import annotations

import hashlib
import json
import re

import material_autoreview
import material_comments
import material_store as store

CLEAR = "review_clear"
RESTORE = "review_restore"
STALE = "ほかの変更がありました。解除せずに一覧を更新して、もう一度確認してください。"
LIMIT = 50
ID = re.compile("[a-f0-9]{32}")
NUMBER = re.compile("[1-9][0-9]{0,8}")


def stamp(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def identity(actor):
    return stamp(["review-owner", actor])


def _snapshot(d):
    lib = store.load_library(d)
    rows = store.source_rows(d)
    export_notes = store.source_notes(rows, lib)
    checks = material_autoreview.public(d)
    comments = material_comments.load(d)
    live = {c["parent_id"] or c["id"] for c in comments["comments"] if not c["withdrawn"]}
    opened = {str(c["no"]) for c in comments["comments"] if c["id"] in live and c["status"] == "open"}
    status = store.read(d / "job.json", {}).get("status")
    running = {str(op.get("no")) for op in lib["requests"].values() if op.get("status") == "running"}
    # Compare selection, competing edits, comment status, source instructions and chapter boundaries.
    state = {}
    upstream = None
    chapter = None
    for row in rows:
        no = str(row["no"])
        if not NUMBER.fullmatch(no) or no in state:
            raise ValueError("場面番号を確認できません。個別に確認してください。")
        manual = lib["flags"].get(no, "")
        source_key, extra = export_notes.get(no, ("", ""))
        memo = "\n".join(filter(None, [manual, "書き出しのメモ　" + str(extra) if extra else ""]))
        if row.get("chapter_index",0) != chapter:
            upstream = None
            chapter = row.get("chapter_index",0)
        mode = store.display_mode(row,lib)
        assets, reason, source = [], "", ""
        ids = store.selected_ids(lib,no)
        note = store.selected_edit_note(lib,no,mode)
        if mode == "image":
            if not ids:
                reason = "画像が未採用です"
            for cid in ids:
                try:
                    c = store.candidate(lib,no,cid)
                    if (not c.get("sha256") or lib["hidden_candidates"].get(cid)
                            or not store.safe_path(d,c["filename"]).is_file()):
                        raise ValueError
                    assets.append((cid,c["filename"],c["sha256"],lib["edit_notes"].get(cid,"")))
                except (KeyError,OSError,ValueError):
                    reason = "採用画像を確認できません"
            upstream = no
        elif mode == "hold":
            source = upstream or ""
            if not upstream or state[upstream]["reason"] or state[upstream]["flag"]:
                reason = "先に同じ章の継続元を確認してください"
            else:
                assets = state[upstream]["assets"][-1:]
            # A break in the chain cannot be skipped by a subsequent hold.
            upstream = no
        elif mode == "none":
            upstream = None
            if not note.strip() and lib["display"].get(no) != "none":
                reason = "「素材なし」の指示を確認してください"
        else:
            reason = "表示方法を確認してください"
            upstream = None
        if mode != "image" and ids:
            reason = "指示と採用内容が一致しません"
        reviews = [checks["reviews"].get(item[0], {}) for item in assets]
        if row.get("error"):
            reason = "生成時のエラーを個別に確認してください"
        elif any(entry.get("status") in material_autoreview.UNFINISHED for entry in reviews):
            reason = "画像を見直し中です"
        if no in opened:
            reason = "未対応のコメントがあります"
        elif status != "completed" or no in running:
            reason = "処理が終わってから確認してください"
        context = stamp([chapter, row.get("sentence"), mode, assets, note, source, source_key, reviews,
                         state[source]["context"] if source else "", reason])
        state[no] = dict(no=no, mode=mode, source=source, assets=assets, context=context, reason=reason,
                         sentence=row.get("sentence",""), note=note, flag=memo, manual=manual,
                         concerns=[str(p) for r in reviews for p in (r.get("problems") or [])],
                         export_key=source_key if extra else "")
    token = stamp([d.name,lib["revision"],lib["selection_revision"],comments["revision"],checks["revision"],status,
                   [(k,v["context"],v["flag"]) for k,v in state.items()]])
    return lib,state,token


def _changed(entry, state, newer):
    no = entry["no"]
    return no in newer or no not in state or bool(state[no]["flag"]) or entry["context"] != state[no]["context"]


def _batches(lib, state, actor):
    """An intervening change of a flag must count even if it was later cleared again."""
    restored, newer = set(), set()
    for item in reversed(lib["history"]):
        action = item.get("action")
        if action == RESTORE:
            restored.add(item["batch"])
            newer.update(item["numbers"])
        elif action == CLEAR:
            same = item["owner"] == identity(actor)
            done = item["operation"] in restored
            records = item["entries"]
            affected = [e["no"] for e in records if _changed(e,state,newer)]
            yield dict(batch=item["operation"], at=item["at"], own=same, restored=done,
                       blocked=affected, can_restore=same and not done and not affected,
                       items=[{"no":e["no"], "memo":e["memo"]} for e in records])
            newer.update(e["no"] for e in records)
        elif action == "undo":
            # Older undo entries identify only the clicked row, not all affected scenes.
            newer.update(state)
        elif action in {"flag","unflag","select","append","clear","earlier","later","image","none","hold"}:
            newer.add(str(item.get("no")))


def preview(d, actor):
    with store.LOCK:
        lib,state,token = _snapshot(d)
        items = []
        for row in state.values():
            if row["flag"]:
                exposed = {k:row[k] for k in ("no","mode","source","sentence","flag","note","reason","concerns")}
                exposed["images"] = [asset[0] for asset in row["assets"]]
                exposed["instructions"] = [asset[3] for asset in row["assets"] if asset[3] and asset[3]!=row["note"]]
                items.append(exposed)
        history = list(_batches(lib,state,actor))
        return dict(version=stamp([identity(actor), token]), revision=lib["revision"], items=items,
                    history=history, limit=LIMIT)


def _plan(d, actor, body, fingerprint):
    lib,state,token = _snapshot(d)
    for event in reversed(lib["history"]):
        if event.get("action") in (CLEAR,RESTORE) and event["operation"]==body["operation"]:
            if event["owner"]!=identity(actor) or event["request"]!=fingerprint:
                raise ValueError("同じ操作番号で内容が変わっています。履歴を確認してください。")
            return None,[],{}
    if body["version"] != stamp([identity(actor), token]):
        raise ValueError(STALE)
    if body["action"]=="clear":
        numbers=body["numbers"]
        if (not isinstance(numbers,list) or not 1<=len(numbers)<=LIMIT or
                any(not isinstance(k,str) or not NUMBER.fullmatch(k) for k in numbers)
                or len(set(numbers))!=len(numbers)):
            raise ValueError("確認した場面を選んでください。")
        entries = []
        for no in numbers:
            row=state.get(no)
            if not row or row["reason"] or not row["flag"]:
                raise ValueError("場面 "+no+" は一括解除できません。もう一度確認してください。")
            entries.append(dict(no=no, memo=row["flag"], manual=row["manual"], export_key=row["export_key"],
                                context=row["context"],
                                selected=[a[0] for a in row["assets"]], mode=row["mode"]))
        media = {k[1]: k[2] for no in numbers for k in state[no]["assets"]}
        return lib, entries, media
    batch=next((b for b in _batches(lib,state,actor) if b["batch"]==body["batch"]),None)
    if not batch or not batch["can_restore"]:
        raise ValueError("解除後の変更があるか、ご自身の操作ではありません。履歴で確認してください。")
    original = next(h for h in reversed(lib["history"]) if h.get("action")==CLEAR and h["operation"]==body["batch"])
    return lib,original["entries"],{}


def apply(d, actor, body):
    action=body.get("action")
    if (action not in ("clear","restore") or not isinstance(body.get("operation"),str)
            or not ID.fullmatch(body["operation"]) or body.get("reviewed") is not True or not actor
            or set(body)!={"action","version","operation","reviewed","numbers" if action=="clear" else "batch"}):
        raise ValueError("確認内容をもう一度お確かめください。")
    fingerprint=stamp(body)
    with store.LOCK:
        lib,entries,media=_plan(d,actor,body,fingerprint)
    if lib is None:
        return
    # Keep image reads outside the library lock. Recheck both the file identities and the plan.
    identities = {}
    for filename, expected in media.items():
        path=store.safe_path(d, filename)
        info=path.stat()
        if store.known_digest(path)!=expected:
            raise ValueError("採用画像の版が違います。解除せずに個別に確認してください。")
        identities[path]=(info.st_ino,info.st_size,info.st_mtime_ns)
    with store.LOCK:
        lib,entries,current=_plan(d,actor,body,fingerprint)
        if lib is None:
            return
        if current!=media or any((s.st_ino,s.st_size,s.st_mtime_ns)!=key
                                 for path,key in identities.items() for s in (path.stat(),)):
            raise ValueError(STALE)
        detail=dict(operation=body["operation"],owner=identity(actor),request=fingerprint)
        if action=="clear":
            for entry in entries:
                lib["flags"].pop(entry["no"], None)
                if entry["export_key"]:
                    lib.setdefault("reviewed_export_notes", {})[entry["no"]] = entry["export_key"]
            detail.update(entries=entries)
        else:
            for entry in entries:
                if entry["manual"]:
                    lib["flags"][entry["no"]] = entry["manual"]
                if entry["export_key"]:
                    lib["reviewed_export_notes"].pop(entry["no"], None)
            detail.update(batch=body["batch"],numbers=[e["no"] for e in entries])
        lib["selection_revision"]+=1
        # This is the only persistent write, including the receipt and the original notes.
        store.commit_library(d,lib,CLEAR if action=="clear" else RESTORE,detail)
