"""Material export queue and versioned restoration. No staff-PC dependency.

A receipt describes an immutable export and its entire editable job. Files are
content-addressed in the private store. An export is a list of ZIP records and
references to the original payloads, not a second upload of the selected images.
"""
import base64
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
import zipfile

import material_comments
import memory_watch
import production_history as history
import material_store as store
import material_archive as archive
from material_peer import CHUNK, HEX, Client, Hold, digest, require

JOB = re.compile(r"[0-9]{8}_[0-9]{6}_[a-z0-9]{6}")
LOCK = threading.RLock()
VERIFY_LOCK = threading.Lock()
WAKE = threading.Event()
LIMIT = 2_000_000_000
LOCAL_BUFFER = 128_000_000
RECOVERY_RESERVE = 2_000_000_000
QUIET_NS = 15 * 60 * 1_000_000_000
current = None
JST = timezone(timedelta(hours=9))


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    require(not path.parent.is_symlink() and not path.is_symlink(), "path")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def regular(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and 0 <= s.st_size <= LIMIT, "unsafe_file")
    return s


def relative(raw):
    require(isinstance(raw, str) and raw and not raw.startswith("/") and len(raw) <= 800
            and "\\" not in raw and ":" not in raw and "\0" not in raw
            and all(t not in ("", ".", "..") for t in raw.split("/")), "path")
    return raw


def blob_table(d):
    lib = store.load_library(d)
    result = {}
    for group in lib["candidates"].values():
        for v in group:
            sha = v["sha256"]
            require(HEX.fullmatch(sha) and v["filename"].startswith("material_assets/")
                    and Path(v["filename"]).stem == sha and len(relative(v["filename"]).split("/")) == 2)
            result[v["filename"]] = sha
    return result


def zip_map(path, data):
    # Store exact headers, CSV, JSON and central directory. Reference the image
    # bodies by digest so a byte-for-byte identical ZIP can be reassembled.
    expected = {(asset.get("archive_filename") or asset["filename"]): asset["sha256"] for row in data["rows"]
                for item in store.row_images(row) if (asset := item.get("asset"))}
    layout = []
    cursor, saved = 0, 0
    # A recovered download may use an unnamed file. Preserve an identical
    # receipt without ever copying a full ZIP into memory or into output/.
    stream = hasattr(path, "read")
    with zipfile.ZipFile(path) as archive, (nullcontext(path) if stream else open(path, "rb")) as source:
        for entry in archive.infolist():
            if entry.filename not in expected:
                continue
            source.seek(entry.header_offset)
            header = source.read(30)
            start = entry.header_offset + 30 + int.from_bytes(header[26:28], "little") + int.from_bytes(header[28:30], "little")
            require(entry.compress_type == zipfile.ZIP_STORED and start >= cursor and header[:4] == b"PK\x03\x04")
            source.seek(cursor)
            saved += start - cursor
            require(saved < 16_000_000)
            layout.append({"raw": base64.b64encode(source.read(start-cursor)).decode()})
            h = hashlib.sha256()
            left = entry.file_size
            while left:
                chunk = source.read(min(CHUNK, left))
                require(chunk)
                h.update(chunk)
                left -= len(chunk)
            require(h.hexdigest() == expected.pop(entry.filename))
            layout.append({"sha": h.hexdigest()})
            cursor = source.tell()
        require(not expected)
        source.seek(cursor)
        tail = source.read(16_000_001)
        require(saved + len(tail) <= 16_000_000)
        layout.append({"raw": base64.b64encode(tail).decode()})
    if stream:
        path.seek(0)
        checksum = hashlib.sha256()
        while part := path.read(CHUNK):
            checksum.update(part)
        path.seek(0)
        return {"zip": layout, "zip_sha": checksum.hexdigest()}
    return {"zip": layout, "zip_sha": store.digest(path)}


def tag(job):
    return digest(job.encode())[:12]


def walk(folder):
    require(not folder.is_symlink() and folder.is_dir(), "folder")
    for path in sorted(folder.iterdir()):
        require(not path.is_symlink(), "link")
        if path.is_dir():
            yield from walk(path)
        else:
            regular(path)
            yield path


def unfinished(name):
    return any(part.startswith(".") for part in Path(name).parts) or name.endswith(".tmp")


def work_stamp(path):
    s = regular(path)
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def held_files(d):
    """An old scratch name is not proof of an active writer. Never remove it.

    Only the isolated backup may keep these files. The staff export, release
    and retirement checks still reject every unfinished name.
    """
    import job_recovery
    exported = regular(d/"material_last_export.json").st_mtime_ns
    cutoff = time.time_ns() - QUIET_NS
    keep = {}
    kinds = {}
    areas = set()
    for path in walk(d):
        name = relative(path.relative_to(d).as_posix())
        if name.startswith("thumbs/") or not unfinished(name):
            continue
        info = work_stamp(path)
        parts = Path(name).parts
        areas.add("root" if len(parts) == 1 else parts[0] if parts[0] in
                  {"images", "material_assets", "material_operations", "images_recovery_originals"} else "other")
        hidden_parent = any(p.startswith(".") for p in parts[:-1])
        known = not hidden_parent and job_recovery._LEFT.fullmatch(path.name)
        kind = ("scratch" if known else "temporary" if name.endswith(".tmp") else
                "hidden_dir" if hidden_parent else "hidden")
        kinds[kind] = kinds.get(kind, 0) + 1
        keep[name] = info
    require(keep and len(keep) < 16000, "changed")
    quiet = all(max(s[3:]) < cutoff for s in keep.values())
    prior = all(max(s[3:]) < exported for s in keep.values())
    print(f"[material-vault] guarded={tag(d.name)} quiet={int(quiet)} prior={int(prior)} "
          f"area={','.join(sorted(areas))} " +
          " ".join(f"{k}={v}" for k, v in sorted(kinds.items())), flush=True)
    require(prior, "later_edit")
    require(quiet, "changing")
    return keep, set(kinds) != {"scratch"}


def files(d, *, keep=None):
    seen = set()
    for path in walk(d):
        name = relative(path.relative_to(d).as_posix())
        # Only generated display cache is excluded. All editing state and
        # uploads, including unselected candidates, are part of the backup.
        if name.startswith("thumbs/"):
            continue
        if unfinished(name):
            require(keep and keep.get(name) == work_stamp(path), "changing")
            seen.add(name)
        yield "job/" + name, path
    require(not keep or seen == keep.keys(), "changed")
    ctx = store.read(d/"material_context.json")
    require(ctx["job_id"] == d.name)
    project = store.project_file(d.parent.parent, ctx["project_id"])
    if project.exists():
        require(not project.parent.is_symlink())
        regular(project)
        yield "project/" + project.name, project


def stamp(p):
    s = regular(p)
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


@memory_watch.phase("vault.snapshot")
def freeze(d, folder, data, zip_path, *, keep=None):
    require(JOB.fullmatch(d.name) and data["context"]["job_id"] == d.name, "job")
    blobs = blob_table(d)
    require(all(regular(d/n).st_size > 0 for n in blobs))
    links = {h: d/name for name, h in blobs.items()}
    listings = {name: stamp(p) for name, p in files(d, keep=keep)}
    require(len(listings) < 16000, "file_limit")
    manifest = {"job": d.name, "revision": data["material_revision"], "selection": data["selection_hash"],
                "when": data["exported_at"], "files": {}, **zip_map(zip_path, data)}
    folder.mkdir(mode=0o700)
    total = 0
    copied = 0
    for name, path in files(d, keep=keep):
        old = listings[name]
        # 候補の絵（material_assets/<印>）は、名前が中身の印で書き換わらない。ここでは読み直さず、倉庫へ送る時（send）に
        # 1枚ずつ照合する。ここは全員の採用・メモを待たせる鍵の中なので、同じ絵を何度も読まない（2026-12-23）
        blob = blobs.get(name[4:]) if name.startswith("job/material_assets/") else None
        sha = blob or store.known_digest(path)
        require(old == stamp(path) and sha == blobs.get(name[4:], sha), "changed")
        manifest["files"][name] = [sha, old[2], old[3]]
        dest = folder/sha
        if dest.exists() or sha in manifest.get("sources", {}):
            continue
        total += old[2]
        require(total <= LIMIT, "case_limit")
        if keep:
            # Recovery runs outside the staff lock. Make a complete copy on the
            # existing disk, with no live inodes or deferred source paths.
            require(shutil.disk_usage(folder).free > old[2] + LOCAL_BUFFER + RECOVERY_RESERVE, "staging_space")
            shutil.copyfile(path, dest)
        elif sha in links:
            os.link(links[sha], dest)
        else:
            # Large originals can be streamed from the live file if the disk is
            # tight. A changed source suspends verification, never cleanup.
            if (old[2] > 512_000 and not name.endswith(".json") and
                    (copied + old[2] > 32_000_000 or
                     shutil.disk_usage(folder).free < old[2] + 500_000_000)):
                manifest.setdefault("sources", {})[sha] = name
                continue
            require(shutil.disk_usage(folder).free > old[2] + LOCAL_BUFFER, "staging_space")
            shutil.copyfile(path, dest)
            copied += old[2]
        require(regular(dest).st_size == old[2] and
                ((not keep and sha in links) or store.digest(dest) == sha), "changed")
    require({name: stamp(p) for name, p in files(d, keep=keep)} == listings, "changed")
    require(all(x.get("sha") is None or (folder/x["sha"]).is_file() for x in manifest["zip"]))
    return manifest


def validate_tree(d, doc, *, edited=False):
    require(d.name == doc["job"])
    refs = blob_table(d)
    for name, sha in refs.items():
        require(regular(d/name).st_size and store.digest(d/name) == sha, "candidate")
    material_comments.load(d)
    hand = store.handoff(d)
    require(hand["context"]["job_id"] == d.name and hand["selection_hash"] == doc["selection"])
    require(edited or hand["material_revision"] == doc["revision"], "revision")
    return hand


def restore_bytes(doc):
    # Count duplicate paths and the rebuilt ZIP as well as unique payloads.
    files = doc["files"].values()
    sizes = {f[0]: f[1] for f in files}
    zip_size = sum(sizes[t["sha"]] if "sha" in t else len(t["raw"]) for t in doc["zip"])
    return sum(f[1] for f in files) + zip_size


@memory_watch.phase("vault.rebuild")
def rebuild(doc, root, gate, *, reserve=0):
    # Restore to a separate empty directory; never extract untrusted ZIP paths.
    job = doc["job"]
    require(JOB.fullmatch(job) and not any(root.iterdir()))
    d = root/"output"/job
    require(shutil.disk_usage(root).free > restore_bytes(doc) + reserve + LOCAL_BUFFER, "restore_space")
    cache = {}
    for name, (sha, size, ns) in doc["files"].items():
        require(HEX.fullmatch(sha))
        prefix, rel = relative(name).split("/", 1)
        require(prefix in ("job", "project") and (prefix == "job" or "/" not in rel))
        path = (d if prefix == "job" else root/"material_projects")/rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            if sha not in cache:
                for oid in doc["objects"][sha]:
                    out.write(gate.get(oid))
            else:
                with cache[sha].open("rb") as src:
                    shutil.copyfileobj(src, out)
        require(regular(path).st_size == size and store.digest(path) == sha, "file")
        os.utime(path, ns=(ns, ns))
        cache[sha] = path
    hand = validate_tree(d, doc)
    project = store.project_file(root, hand["context"]["project_id"])
    if project.exists():
        require(job in store.get_project(root, project.stem)["jobs"])
    zip_file = root / ("materials_" + job + ".zip")
    with zip_file.open("xb") as stream:
        for item in doc["zip"]:
            if "raw" in item:
                stream.write(base64.b64decode(item["raw"], validate=True))
            else:
                with cache[item["sha"]].open("rb") as src:
                    shutil.copyfileobj(src, stream)
    require(store.digest(zip_file) == doc["zip_sha"], "zip")
    with zipfile.ZipFile(zip_file) as z:
        require(z.testzip() is None and len(set(z.namelist())) == len(z.namelist()))
        meta = json.loads(z.read("material-handoff.json"))
        require(meta["context"]["job_id"] == job and meta["selection_hash"] == doc["selection"]
                and meta["material_revision"] == doc["revision"] and "採用素材.csv" in z.namelist())
    return d, hand


def edit_probe(d):
    # Only called in a disposable, freshly reconstructed tree.
    lib = store.load_library(d)
    old = lib["revision"]
    lib.setdefault("edit_notes", {})["_restore_check"] = "復元確認"
    store.commit_library(d, lib, "restore-check")
    loaded = store.load_library(d)
    require(loaded["revision"] > old and loaded["edit_notes"]["_restore_check"] == "復元確認", "editing")


def read(path):
    require(regular(path).st_size <= 32_000_000)
    return json.loads(path.read_bytes())


def log_error(action, exc, job=""):
    reason = str(exc) if isinstance(exc, Hold) else type(exc).__name__
    print(f"[material-vault] held={action} job={tag(job)} reason={reason}", flush=True)


def publication(packet, now):
    require(isinstance(packet, str) and len(packet) <= 1400)
    raw = base64.b64decode(packet, validate=True)
    archive.PUBLIC.verify(raw[:64], raw[64:])
    p = json.loads(raw[64:])
    if p["purpose"] in (history.PURPOSE, history.LINK_ONLY):
        return history.verify(packet, now, allow_links=True)
    if p["purpose"] == "material-dedup-v1":
        return archive.verify(packet, now)
    require(p["purpose"] == "material-public-v2" and
            (not p["job"] or JOB.fullmatch(p["job"])) and
            (not p["script"] or HEX.fullmatch(p["script"])) and
            re.fullmatch(r"[a-zA-Z0-9]{8}", p["card"]) and
            re.fullmatch(r"[a-zA-Z0-9_-]{11}", p["video"]) and
            p["channel"] in ("otona", "economy", "russia") and
            type(p["checked"]) is int and type(p["published"]) is int and
            0 < p["published"] <= p["checked"] - 30 * archive.DAY and
            0 <= now - p["checked"] < archive.MAX_AGE, "publication")
    return p


def matches(hand, proof):
    ctx = hand["context"]
    return ((not proof["job"] or ctx["job_id"] == proof["job"])
            and ctx["channel_id"] == proof["channel"] and archive.same_project(hand, proof)
            and ("revision" not in proof or (proof["revision"] == hand["material_revision"]
                 and proof["selection"] == hand["selection_hash"])))


def fetch(gate, oid):
    doc = json.loads(gzip.decompress(gate.get(oid)))
    require(doc["version"] == 1 and JOB.fullmatch(doc["job"]))
    return doc


def verify_copy(doc, gate, scratch):
    # The service's /tmp has a separate quota which disk_usage cannot see.
    # Only the disposable verification tree belongs here, never a live job.
    require(scratch.is_dir() and not scratch.is_symlink(), "restore_space")
    require(VERIFY_LOCK.acquire(blocking=False), "busy")
    try:
        # A forced restart may have interrupted the context manager. Count
        # leftover private trees only. Never delete or reuse an earlier tree.
        left = sum(p.name.startswith("verify-") for p in scratch.iterdir())
        free = shutil.disk_usage(scratch).free
        need = restore_bytes(doc) + RECOVERY_RESERVE + LOCAL_BUFFER
        if left or free < need + 1_000_000_000:
            print(f"[material-vault] verify_warning left={left} free={free} need={need}", flush=True)
        require(left < 2, "verify_leftovers")
        require(free > need, "restore_space")
        with tempfile.TemporaryDirectory(prefix="verify-", dir=scratch) as tmp:
            root = Path(tmp)
            d, hand = rebuild(doc, root, gate, reserve=RECOVERY_RESERVE)
            require(shutil.disk_usage(root).free > RECOVERY_RESERVE + LOCAL_BUFFER, "restore_space")
            edit_probe(d)
        return hand
    finally:
        VERIFY_LOCK.release()


def check_restore(gate, oid, job, *, scratch):
    doc = fetch(gate, oid)
    require(doc["job"] == job)
    return doc, verify_copy(doc, gate, scratch)


class LocalSnapshot:
    """Validate a waiting export even when no peer space is available.
    This check alone can NEVER authorise removing even one server file.
    """
    def __init__(self, folder):
        self.folder = folder

    def get(self, part):
        sha, offset = part
        require(HEX.fullmatch(sha))
        file = self.folder/sha
        regular(file)
        with file.open("rb") as source:
            source.seek(offset)
            return source.read(CHUNK)

    def verify(self, *, announce=True, scratch=None):
        folder = self.folder
        doc = json.loads(gzip.decompress((folder/"receipt.gz").read_bytes()))
        require(not doc.get("sources"), "live_references")
        doc["objects"] = {sha: [(sha, i) for i in range(0, n, CHUNK)]
                          for sha, n, _ in doc["files"].values()}
        if scratch is None and current is not None:
            scratch = current.state
        if scratch is None:
            # Standalone checks on a PC still use its short, private temp path.
            with tempfile.TemporaryDirectory(prefix="restore-queued-") as tmp:
                d, _ = rebuild(doc, Path(tmp), self)
                edit_probe(d)
        else:
            verify_copy(doc, self, scratch)
        save(folder/"local_ok", encode(dict(when=int(time.time()), zip_sha=doc["zip_sha"])))
        if announce:
            print(f"[material-vault] locally_verified={tag(doc['job'])} source={doc['origin']} "
                  f"files={len(doc['files'])}", flush=True)


class Vault:
    def __init__(self, module, read_only):
        self.module = module
        self.read_only = read_only
        self.root = Path(module.OUTPUT_ROOT)
        self.state = self.root / "material_vault"
        self.pending = self.state / "pending"
        self.ready = self.state / "ready"
        self.cold = self.state / "cold"
        for path in (self.state, self.pending, self.ready, self.cold):
            path.mkdir(mode=0o700, exist_ok=True)
            require(not path.is_symlink())
        self.requests = set()
        self.sending = ""  # いま送っている控え。新しい控えができても、これは消さない
        self.pending_lock = threading.Lock()
        self.backfilled = False
        self.retry = set()
        self.last_count = None
        self.last_history_summary = None

    def audit(self, **event):
        """Small daily records, local only. Do not log users or publication proofs."""
        now = datetime.now(JST)
        day = self.state/"daily"/(now.date().isoformat()+".json")
        previous = read(day) if day.exists() else {}
        item = dict(at=now.isoformat(), **event)
        if event.get("scan"):
            # A restart can add a second scan. Do not count the same run twice.
            previous.setdefault("scans", {})[str(event["scan"]["checked"])] = event["scan"]
        elif "result" in event:
            previous.setdefault("decisions", {})[event["key"]] = item
        else:
            previous.update(item)
        save(day, encode(previous))
        # Count unique daily decisions, never retries. The original public-v2
        # checker used "unmatched"; only the new policy can return "no_match".
        decisions = [r for k, r in previous.get("decisions", {}).items() if k.startswith("public-")
                     and (r.get("policy") == history.PURPOSE or r.get("result") == "no_match")]
        if event.get("policy") in (history.PURPOSE, history.LINK_ONLY):
            batch = [r for r in previous["decisions"].values()
                     if r.get("policy") in (history.PURPOSE, history.LINK_ONLY) and
                     r.get("review") == event.get("review")]
            outcomes = [r["result"] for r in batch]
            print(f"[release-batch] checked={len(batch)} no_match={outcomes.count('no_match')} "
                  f"linked_only={outcomes.count('linked_only')} retired={outcomes.count('retired')} "
                  f"already={outcomes.count('already_done')} free={shutil.disk_usage(self.state).free}", flush=True)
        results = [r["result"] for r in decisions]
        summary = (now.date(), len(results), results.count("no_match"), results.count("retired"),
                   results.count("already_done"), results.count("no_media"))
        if summary != self.last_history_summary:
            date, checked, unmatched, done, previous_jobs, empty = summary
            held = checked - unmatched - done - previous_jobs - empty
            print(f"[production-history] day={date} checked={checked} unmatched={unmatched} "
                  f"retired={done} already={previous_jobs} no_media={empty} held={held}", flush=True)
            self.last_history_summary = summary

    @memory_watch.phase("vault.daily", detail=False)
    def daily(self, space, now):
        if not getattr(self.module, "_space_checked", True):
            return
        snapshot = getattr(self.module, "_space_snapshot", None)
        if snapshot:
            self.audit(scan=snapshot)
            self.module._space_snapshot = None
            self.last_count = datetime.fromtimestamp(snapshot["checked"], JST).date()
        if self.last_count != now.date() and now.hour >= 4:
            guard = self.module._deploy_guard
            if guard.intake_open() and not guard._busy():
                import material_space
                snapshot = material_space.scan(self.module, self.read_only)
                if snapshot:
                    self.audit(scan=snapshot)
                    self.last_count = now.date()
                    self.backfilled = False
        self.audit(free=shutil.disk_usage(self.state).free, peer=space,
                   pending=len(list(self.pending.glob("*/receipt.gz"))),
                   verified=len(list(self.ready.glob("*/*.json"))),
                   cold=len(list(self.cold.glob("*.json"))))

    def enqueue(self, d, data, path, origin):
        require(not self.read_only() and d.parent == self.root/"output")
        require(shutil.disk_usage(self.state).free >= LOCAL_BUFFER, "space")
        folder = self.pending / (d.name + "-" + uuid.uuid4().hex)
        try:
            doc = freeze(d, folder, data, path)
            doc.update(version=1, origin=origin)
            save(folder/"receipt.gz", gzip.compress(encode(doc), mtime=0))
        except Exception:
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
            raise
        dropped = self.drop_older(d.name, folder)
        print(f"[material-vault] queued={tag(d.name)} origin={origin} replaced={dropped}", flush=True)
        WAKE.set()

    def drop_older(self, job, newest):
        """送り先の空きが無い間、書き出しのたびに控えが溜まり続けていた（2026-12-23）。

        新しい控えには、その時点の採用・指示・書き出した内容がすべて入る。消すのは、まだ1つも送っていない
        同じ回の古い控えだけ。送っている途中の物と、送り終えて照合を待つ物（oid あり）は残す。
        """
        dropped = 0
        with self.pending_lock:
            for folder in self.pending.glob(job + "-*"):
                if (folder == newest or folder.name == self.sending or folder.is_symlink()
                        or not re.fullmatch(re.escape(job) + "-[a-f0-9]{32}", folder.name)
                        or not (folder/"receipt.gz").is_file() or (folder/"oid").exists()):
                    continue
                try:
                    shutil.rmtree(folder)
                    dropped += 1
                except OSError as exc:
                    log_error("older", exc, job)
        return dropped

    def connect(self):
        gate = Client(self.root)
        space = gate.space()
        note = self.state / "recovery.json"
        if not note.exists():
            require(space["available"] > 65536, "reserve")
            escrow = gate.escrow()
            probe = os.urandom(128)
            oid = gate.put(probe)
            require(gate.get(oid) == probe, "probe")
            save(note, encode(dict(escrow=escrow, probe=oid, check=digest(probe))))
        record = read(note)
        require(digest(gate.get(record["probe"])) == record["check"], "readback")
        key = gate.request("GET", record["escrow"])
        require(digest(key) == record["escrow"] and key.startswith(b"SMV1KEY1"), "escrow")
        return gate, space

    def send(self, gate, folder):
        require(not self.read_only() and not folder.is_symlink())
        receipt = folder/"receipt.gz"
        require(regular(receipt).st_size < CHUNK)
        doc = json.loads(gzip.decompress(receipt.read_bytes()))
        job = doc["job"]
        require(JOB.fullmatch(job) and folder.name.startswith(job+"-"))
        require(not doc.get("local_only"), "local_only")
        ref = self.ready / job / (folder.name + ".json")
        cache = self.state/"objects.json"
        objects = read(cache) if cache.exists() else {}
        sizes = {sha: size for sha, size, _ in doc["files"].values()}
        needed = sum(n + 9000 * (1 + n // CHUNK) for h, n in sizes.items() if h not in objects)
        if not (folder/"oid").exists():
            # Leave room for compressed text histories when full image sets no longer fit.
            require(gate.space()["available"] >= needed + receipt.stat().st_size + 24_000_000, "reserve")
            sources = doc.pop("sources", {})
            for sha, size in sizes.items():
                require(HEX.fullmatch(sha))
                if sha in objects:
                    continue
                source = folder / sha
                if sha in sources:
                    name = relative(sources[sha])
                    require(name.startswith("job/"))
                    source = store.safe_path(self.root/"output"/job, name[4:])
                require(regular(source).st_size == size and store.digest(source) == sha, "staged_file")
                parts = []
                h = hashlib.sha256()
                with source.open("rb") as f:
                    while part := f.read(CHUNK):
                        require(not self.read_only())
                        h.update(part)
                        parts.append(gate.put(part))
                require(h.hexdigest() == sha)
                objects[sha] = parts
                if len(objects) % 40 == 0:
                    save(cache, encode(objects))
            save(cache, encode(objects))
            doc["objects"] = {sha: objects[sha] for sha in sizes}
            doc["escrow"] = read(self.state/"recovery.json")["escrow"]
            oid = gate.put(gzip.compress(encode(doc), mtime=0))
            save(folder/"oid", encode(oid))
        oid = read(folder/"oid")
        restored, hand = check_restore(gate, oid, job, scratch=self.state)
        require(restored["files"] == doc["files"] and restored["zip_sha"] == doc["zip_sha"])
        require(not self.read_only())
        save(ref, encode(dict(oid=oid, when=doc["when"], selection=doc["selection"], revision=doc["revision"],
                              origin=doc["origin"], zip_sha=doc["zip_sha"], verified=int(time.time()))))
        # The source tree has not been touched. Drop only this queue's scratch snapshot.
        shutil.rmtree(folder)
        print(f"[material-vault] verified={tag(job)} source={doc['origin']} files={len(doc['files'])} "
              f"unique={sum(sizes.values())} ready={int(hand['ready_for_editing'])}", flush=True)



    def earlier_recovery(self, d, last):
        """A second staff export can supersede a verified, unsent reconstruction.
        An old queue entry, an original ZIP or a transfer in progress is protected.
        """
        previous = list(self.pending.glob(d.name+"-*"))
        if not previous:
            return None
        require(len(previous) == 1, "pending")
        folder = previous[0]
        receipt = folder/"receipt.gz"
        require(not folder.is_symlink() and folder.name != self.sending and not (folder/"oid").exists()
                and (folder/"local_ok").is_file() and regular(receipt).st_size < CHUNK, "pending")
        old = json.loads(gzip.decompress(receipt.read_bytes()))
        require(old["job"] == d.name and old["origin"] == "reconstructed" and "local_only" in old
                and old["zip_sha"] == read(folder/"local_ok")["zip_sha"]
                and datetime.fromisoformat(old["when"]) < datetime.fromisoformat(last["exported_at"]), "pending")
        return folder

    def recover_export(self, d, last, keep, local_only):
        """Publish only after a full disposable restore. Never alter the live tree."""
        import material_routes

        def idle():
            guard = self.module._deploy_guard
            require(not self.read_only() and not (self.state/"stop").exists()
                    and guard.intake_open() and not guard._busy() and not history.retired(d)
                    and not any(k[0] == d.name for k in material_routes.ACTIVE), "busy")

        def check_export():
            require(read(d/"material_last_export.json") == last, "changed")
            hand = store.handoff(d, verify=False)
            require(last["revision"] == hand["material_revision"] and
                    last["selection_hash"] == hand["selection_hash"], "later_edit")
            hand["exported_at"] = last["exported_at"]
            return hand

        require(d.parent == self.root/"output" and keep and JOB.fullmatch(d.name), "job")
        idle()
        previous = self.earlier_recovery(d, last)
        before = {name: work_stamp(p) for name, p in files(d, keep=keep)}
        require(len(before) < 16000, "file_limit")
        hand = check_export()
        require(shutil.disk_usage(self.state).free > RECOVERY_RESERVE + LOCAL_BUFFER, "staging_space")
        # Nothing in this temporary tree is visible to transfer or cleanup.
        with tempfile.TemporaryDirectory(dir=self.state, prefix="recover-") as tmp:
            staged = Path(tmp)/"snapshot"
            with tempfile.TemporaryDirectory() as scratch:
                path = Path(scratch)/"backfill.zip"
                material_routes.write_export(d, hand, path, True)
                idle()
                doc = freeze(d, staged, hand, path, keep=keep)
            doc.update(version=1, origin="reconstructed", local_only=local_only)
            packed = gzip.compress(encode(doc), mtime=0)
            require(len(packed) < CHUNK, "receipt_size")
            save(staged/"receipt.gz", packed)
            idle()
            LocalSnapshot(staged).verify(announce=False, scratch=self.state)
            dest = self.pending / (d.name + "-" + uuid.uuid4().hex)
            idle()
            with store.LOCK:
                check_export()
                require(before == {n: work_stamp(p) for n, p in files(d, keep=keep)}, "changed")
                require(self.earlier_recovery(d, last) == previous and not (self.ready/d.name).exists()
                        and not (self.cold/(d.name+".json")).exists(), "newer")
                require(not self.read_only() and not (self.state/"stop").exists(), "busy")
                staged.rename(dest)
                if previous:
                    self.drop_older(d.name, dest)
        print(f"[material-vault] locally_verified={tag(d.name)} source=reconstructed "
              f"files={len(before)} kept={len(keep)} local_only={int(local_only)} "
              f"unique={sum({h: n for h, n, _ in doc['files'].values()}.values())}", flush=True)
        if not local_only:
            WAKE.set()

    @memory_watch.phase("vault.backfill")
    def backfill(self, gate, only=None):
        """Rebuild a previous export only if revision and selection still agree.
        These are clearly tagged reconstructions, never claimed as original downloads.
        """
        import material_routes
        records = []
        for path in (self.root/"output").glob("*/material_last_export.json"):
            d = path.parent
            if only is not None and d.name not in only:
                continue
            if (not JOB.fullmatch(d.name) or d.is_symlink() or history.retired(d) or (self.ready/d.name).exists()
                    or (self.cold/(d.name+".json")).exists()):
                continue
            try:
                waiting = any(self.pending.glob(d.name+"-*"))
                if waiting:
                    self.earlier_recovery(d, read(path))
                keep, local_only = None, False
                try:
                    amount = sum(regular(p).st_size for _, p in files(d))
                    if waiting:
                        continue
                except Hold as exc:
                    if str(exc) != "changing":
                        raise
                    keep, local_only = held_files(d)
                    amount = sum(regular(p).st_size for _, p in files(d, keep=keep))
                records.append((amount, d, keep, local_only))
            except Exception as exc:
                if isinstance(exc, Hold) and str(exc) == "pending":
                    continue
                log_error("inventory", exc, d.name)
                if isinstance(exc, Hold) and str(exc) in ("changing", "changed"):
                    self.retry_export(d.name)
        for amount, d, keep, local_only in sorted(records):
            try:
                require(not self.read_only() and not self.module._deploy_guard._busy(), "busy")
                last = read(d/"material_last_export.json")
                if keep:
                    self.recover_export(d, last, keep, local_only)
                    continue
                with store.LOCK:
                    hand = store.handoff(d)
                    require(last["revision"] == hand["material_revision"] and
                            last["selection_hash"] == hand["selection_hash"], "later_edit")
                    hand["exported_at"] = last["exported_at"]
                require(shutil.disk_usage(self.state).free > LOCAL_BUFFER + 64_000_000, "space")
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp)/"backfill.zip"
                    material_routes.write_export(d, hand, path, True)
                    with store.LOCK:
                        require(read(d/"material_last_export.json") == last and
                                store.load_library(d)["revision"] == last["revision"], "changed")
                        self.enqueue(d, hand, path, "reconstructed")
                for folder in self.pending.glob(d.name+"-*"):
                    if (folder/"receipt.gz").is_file():
                        self.transfer(gate, folder)
            except Exception as exc:
                log_error("prior_export", exc, d.name)
                if isinstance(exc, Hold) and str(exc) in ("busy", "changing", "changed"):
                    self.retry_export(d.name)
                self.audit(key="prior-"+tag(d.name), result=str(exc) if isinstance(exc, Hold) else type(exc).__name__)

    def retry_export(self, job):
        with LOCK:
            self.retry.add(job)

    @memory_watch.phase("vault.transfer")
    def transfer(self, gate, folder):
        with self.pending_lock:
            if not (folder/"receipt.gz").is_file():
                return  # 一覧を読んだ後に、新しい控えへ置き換わった
            self.sending = folder.name
        try:
            self._transfer(gate, folder)
        finally:
            self.sending = ""

    def _transfer(self, gate, folder):
        try:
            require(gate is not None, "offline")
            self.send(gate, folder)
        except Exception:
            if not (folder/"local_ok").exists() and (folder/"receipt.gz").is_file():
                LocalSnapshot(folder).verify(scratch=self.state)
            raise

    def accept(self, packet):
        publication(packet, time.time())
        with LOCK:
            self.requests.add(packet)
        WAKE.set()

    def eligible(self, job, doc, proof):
        import material_routes
        d = self.root/"output"/job
        require(not self.read_only() and not any(self.pending.glob(job+"-*")) and
                not any(k[0] == job for k in material_routes.ACTIVE), "busy")
        require(not (self.cold/(job+".json")).exists(), "already_cold")
        hand = validate_tree(d, doc)
        require(matches(hand, proof) and hand["ready_for_editing"] and not hand["missing"]
                and hand["review_comments"]["open"] == 0
                and all(x["status"] in ("completed", "failed") for x in hand["operations"]), "in_use")
        live = {}
        for name, path in files(d):
            s = stamp(path)
            require(s[3] <= proof["published"] * 1_000_000_000, "later_edit")
            live[name] = [store.digest(path), s[2], s[3]]
            require(stamp(path) == s)
        require(live == doc["files"], "changed")
        return hand

    def retire(self, gate, packet, ref):
        import studio_operations as ops
        job = ref.parent.name
        proof = publication(packet, time.time())
        require(JOB.fullmatch(job) and (not proof["job"] or proof["job"] == job))
        receipt = read(ref)
        doc = fetch(gate, receipt["oid"])
        require(doc["job"] == job and receipt["zip_sha"] == doc["zip_sha"])
        self.eligible(job, doc, proof)
        # Re-read every encrypted object AFTER the full public interval.
        checked, hand = check_restore(gate, receipt["oid"], job, scratch=self.state)
        require(doc == checked and matches(hand, proof))
        selected = {v["asset"]["filename"] for row in hand["rows"]
                    for v in store.row_images(row) if v.get("asset")}
        # Retain originals, selected assets, notes, history and all project metadata.
        d = self.root/"output"/job
        targets = sorted(set(blob_table(d)) - selected)
        if not targets:
            return 0
        guard = self.module._deploy_guard
        with guard.lock, LOCK:
            require(guard.intake_open() and not guard._busy() and
                    not (self.state/"stop").exists(), "busy")
            with ops._LOCK:
                require(not ops._RUNNING and not ops._UNSAVED and
                        store.LOCK.acquire(blocking=False), "busy")
                try:
                    self.eligible(job, doc, publication(packet, time.time()))
                    require(shutil.disk_usage(self.state).free > 8_000_000, "journal")
                    for name in targets:
                        require(re.fullmatch(r"material_assets/[a-f0-9]{64}\.(?:png|jpg|jpeg|webp)", name)
                                and doc["files"]["job/"+name][0] == Path(name).stem
                                and doc["files"]["job/"+name][1] <= 50_000_000)
                    marker = self.cold/(job+".json")
                    save(marker, encode(dict(job=job, oid=receipt["oid"], names=targets)))
                    before = shutil.disk_usage(self.state).free
                    released = 0
                    for name in targets:
                        path = d / name
                        require(not self.read_only() and not path.parent.is_symlink() and
                                regular(path).st_mtime_ns == doc["files"]["job/"+name][2]
                                and store.digest(path) == Path(name).stem)
                        st = regular(path)
                        path.unlink()
                        if st.st_nlink == 1:
                            released += getattr(st, "st_blocks", 0) * 512
                    after = shutil.disk_usage(self.state).free
                    print(f"[material-vault] retired={tag(job)} files={len(targets)} "
                          f"last_link_bytes={released} free_before={before} free_after={after}", flush=True)
                    self.audit(key="retired-"+tag(job), result="retired", files=len(targets),
                               last_link_bytes=released, free_before=before, free_after=after)
                    return len(targets)
                finally:
                    store.LOCK.release()

    def restore(self, job, gate=None):
        if not JOB.fullmatch(job):
            return
        marker = self.cold/(job+".json")
        if not marker.exists():
            return
        with LOCK:
            if not marker.exists():
                return
            require(not self.read_only())
            record = read(marker)
            gate = gate or Client(self.root)
            doc = fetch(gate, record["oid"])
            require(job == record["job"] == doc["job"])
            d = self.root/"output"/job
            require(not d.is_symlink() and not (d/"material_assets").is_symlink())
            files_to_load = {}
            allowed = blob_table(d)
            for name in record["names"]:
                sha, size, ns = doc["files"]["job/"+relative(name)]
                require(allowed[name] == sha and size <= 50_000_000 and not (d/name).is_symlink())
                if (d/name).exists():
                    require(store.digest(d/name) == sha, "conflict")
                else:
                    files_to_load[name] = (sha, size, ns)
            require(shutil.disk_usage(d).free > sum(s for _, s, _ in files_to_load.values())
                    + 67_108_864, "restore_space")
            # Never overwrite a concurrently restored or edited file. The journal
            # remains until the whole job is available, even on interruption.
            for name, (sha, size, ns) in files_to_load.items():
                raw = b"".join(gate.get(x) for x in doc["objects"][sha])
                require(len(raw) == size and digest(raw) == sha)
                with tempfile.TemporaryDirectory(dir=self.state) as temp:
                    path = Path(temp)/sha
                    save(path, raw)
                    os.utime(path, ns=(ns, ns))
                    with store.LOCK:
                        require(not self.read_only() and store.digest(path) == sha)
                        os.link(path, d/name)
            validate_tree(d, doc)
            save(self.state/"reopened"/(job+".json"), encode(record["oid"]))
            marker.unlink()
            print(f"[material-vault] reopened={tag(job)}", flush=True)

    def pending_media(self, d, targets, plan=None):
        """Release only duplicate temporary images of a verified project.

        Keep the export receipt, previous settings and any unmatched files.
        A pending directory is never trusted as a source of relative paths.
        """
        found = {}
        for folder in self.pending.glob(d.name + "-*"):
            require(not folder.is_symlink() and re.fullmatch(re.escape(d.name) + "-[a-f0-9]{32}", folder.name))
            receipt = folder/"receipt.gz"
            require(regular(receipt).st_size < CHUNK and not (folder/"oid").exists(), "pending")
            doc = json.loads(gzip.decompress(receipt.read_bytes()))
            require(doc["job"] == d.name and doc["version"] == 1, "pending")
            for rel, (sha, size, _) in doc["files"].items():
                if not rel.startswith("job/") or rel[4:] not in targets:
                    continue
                require(HEX.fullmatch(sha))
                file = folder/sha
                if not file.exists():
                    continue
                attrs = history.stamp(file)
                key = folder.name + "/" + sha
                if plan is None:
                    original = d / relative(rel[4:])
                    if attrs[2] == size and store.digest(original) == sha and store.digest(file) == sha:
                        found[key] = attrs
                elif key in plan:
                    require(not self.read_only() and not (self.state/"stop").exists() and
                            not history.pinned(d) and not (history.archive_dir(d)/"stop").exists() and
                            attrs == plan[key] and store.digest(file) == sha, "pending_changed")
                    file.unlink()
        return found

    def process_history(self, gate, packet, proof):
        import studio_operations as ops
        import material_routes
        if proof["channel"] == "russia":
            raw = packet.encode("ascii")
            gate.request("POST", digest(raw), raw)

        def mirror(data):
            require(len(data) <= CHUNK and gate.space()["available"] > len(data) + 65536, "history_reserve")
            oid = gate.put(data)
            require(gate.get(oid) == data, "history_readback")
            return oid

        def safe(d):
            return (not self.read_only() and not (self.state/"stop").exists()
                    and not (self.cold/(d.name+".json")).exists()
                    and not any(k[0] == d.name for k in material_routes.ACTIVE))

        guard = self.module._deploy_guard
        with guard.lock, LOCK, history.LOCK:
            require(guard.intake_open() and not guard._busy(), "busy")
            with ops._LOCK:
                require(not ops._RUNNING and not ops._UNSAVED and
                        store.LOCK.acquire(blocking=False), "busy")
                try:
                    return history.cleanup(self.root/"output", packet, False, safe, mirror, self.pending_media)
                except history.Hold as exc:
                    raise Hold(str(exc)) from exc
                finally:
                    store.LOCK.release()

    @memory_watch.phase("vault.publication", detail=False)
    def process(self, gate, packet):
        p = publication(packet, time.time())
        if p["purpose"] in (history.PURPOSE, history.LINK_ONLY):
            return self.process_history(gate, packet, p)
        # Older proofs never authorize the publication-based image policy.
        if os.environ.get("RENDER_SERVICE_ID"):
            return "legacy_proof"
        # Require one unambiguous job across the live studio, even for exact text.
        matched = []
        for ctx_path in (self.root/"output").glob("*/material_context.json"):
            job = ctx_path.parent.name
            if not JOB.fullmatch(job) or (p["job"] and job != p["job"]):
                continue
            ctx = read(ctx_path)
            if ctx["channel_id"] != p["channel"] or ctx["job_id"] != job:
                continue
            if archive.same_project({"context": ctx, "rows": store.source_rows(ctx_path.parent)}, p):
                matched.append(job)
        if len(matched) != 1:
            return "ambiguous" if matched else "unmatched"
        job = matched[0]
        if (self.cold/(job+".json")).exists():
            return "already_cold"
        refs = list((self.ready/job).glob("*.json"))
        require(refs, "no_backup")
        ref = max(refs, key=lambda x: read(x)["when"])
        recent = self.state/"reopened"/(job+".json")
        if recent.exists() and read(recent) == read(ref)["oid"]:
            return "reopened"
        return "retired" if self.retire(gate, packet, ref) else "no_unused_candidates"

    def run(self):
        last_check = 0
        while True:
            WAKE.clear()
            try:
                if not self.read_only() and not (self.state/"stop").exists():
                    gate, space = None, None
                    try:
                        gate, space = self.connect()
                    except Exception as exc:
                        log_error("peer", exc)
                    try:
                        self.daily(space, datetime.now(JST))
                    except Exception as exc:
                        log_error("daily", exc)
                    if gate and time.time() - last_check > 3600:
                        print("[material-vault] readback=ok " + " ".join(
                            f"{k}={space[k]}" for k in ("free", "reserve", "used", "available")), flush=True)
                        last_check = time.time()
                    for folder in sorted(self.pending.iterdir()):
                        if (not (folder/"receipt.gz").is_file() or
                                history.retired(self.root/"output"/folder.name.split("-", 1)[0])):
                            continue
                        try:
                            self.transfer(gate, folder)
                        except Exception as exc:
                            log_error("send", exc, folder.name[:22])
                            self.audit(key="queue-"+tag(folder.name), result=str(exc) if isinstance(exc, Hold)
                                       else type(exc).__name__)
                    if ((not self.backfilled or self.retry) and getattr(self.module, "_space_checked", True)
                            and not self.module._deploy_guard._busy()):
                        with LOCK:
                            only = self.retry if self.backfilled else None
                            self.retry = set()
                        print("[material-vault] prior_exports=checking", flush=True)
                        self.backfill(gate, only)
                        self.backfilled = True
                        print(f"[material-vault] prior_exports=done free={shutil.disk_usage(self.state).free} "
                              f"pending={len(list(self.pending.glob('*/receipt.gz')))} "
                              f"local_ok={len(list(self.pending.glob('*/local_ok')))} "
                              f"verified={len(list(self.ready.glob('*/*.json')))}", flush=True)
                    if gate is None:
                        WAKE.wait(900)
                        continue
                    with LOCK:
                        requests = self.requests.copy()
                    for packet in requests:
                        proof = json.loads(base64.b64decode(packet)[64:])  # verified on accept
                        policy = proof["purpose"]
                        key = "public-" + tag(packet)
                        if policy in (history.PURPOSE, history.LINK_ONLY):
                            key = ("link-" if policy == history.LINK_ONLY else "public-") + tag(proof["video"])
                        try:
                            result = self.process(gate, packet)
                            self.audit(key=key, result=result, policy=policy, review=proof["checked"])
                        except Exception as exc:
                            log_error("publication", exc)
                            self.audit(key=key, policy=policy, review=proof["checked"],
                                       result=str(exc) if isinstance(exc, Hold) else type(exc).__name__)
                            # A permanent mismatch must wait for a fresh daily
                            # check. Don't re-scan the same folders on each heartbeat.
                            permanent = isinstance(exc, Hold) and str(exc) in {
                                "later_edit", "protected", "ambiguous", "publication_conflict",
                                "settings", "incomplete", "revision", "editing", "in_use"}
                            if not permanent and time.time() - publication_time(packet) < archive.MAX_AGE:
                                continue
                        with LOCK:
                            self.requests.discard(packet)
            except Exception as exc:
                log_error("worker", exc)
            WAKE.wait(900)


def publication_time(packet):
    return json.loads(base64.b64decode(packet)[64:])["checked"]


def start(module, read_only):
    global current
    if os.environ.get("RENDER_SERVICE_ID") and not read_only() and current is None:
        import material_identity
        try:
            material_identity.load(module.OUTPUT_ROOT, create=True)
            current = Vault(module, read_only)
            print("[production-history] policy=studio-history-v1 ready=materials", flush=True)
            threading.Thread(target=current.run, name="material-vault", daemon=True).start()
        except Exception as exc:
            log_error("startup", exc)
            if (Path(module.OUTPUT_ROOT)/"material_vault"/"cold").exists():
                raise


def capture_export(d, data, path, record):
    if current is not None:
        try:
            current.enqueue(d, data, path, "staff" if record else "legacy")
        except Exception as exc:
            log_error("snapshot", exc, d.name)
            if record and isinstance(exc, Hold) and str(exc) == "changing":
                current.retry_export(d.name)


def before_job(job):
    if current is not None and isinstance(job, str):
        try:
            current.restore(job)
        except Exception as exc:
            log_error("restore", exc, job)
            return False
    return True
