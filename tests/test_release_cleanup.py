"""公開から30日たった回の絵の片付け。偽の公開動画と試験用の案件で、消す物・残す物・見送る物を確かめる。"""
import base64
import io
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import material_routes
import material_store as store
import material_vault as vault
import production_history as history
import release_cleanup
import release_match as rules
import studio_operations
from test_materials import studio  # noqa: F401
from test_material_vault import setup, submit  # noqa: F401

DAY = rules.DAY
VIDEO = "Abc-123_xYZ"
OTHER = "Zzz-999_aBC"
SCRIPT = "".join(f"第{n}の話では、価格と供給の関係が{n * 37}年にどう変わったのかを、当時の記録と{n * 11}枚の地図から順番に見ていきます。" for n in range(1, 40))
SPOKEN = SCRIPT.replace("順番に", "順に")  # 字幕は、原稿と少しだけ違う
KEY = Ed25519PrivateKey.generate()


def north():
    """同じ制作に入っている、まだ公開していない後編の原稿。"""
    return "".join(f"{40 + k}日目の冬、港を出た{k * 13 + 1}隻の船と、雪の線路を走る{k * 7 + 1}本の列車が、"
                   f"北の町へ石炭と小麦を届けました。" for k in range(1, 12))


def make(root, days, text=SCRIPT, seconds="000000", legacy=True):
    """days 日前に作った、古い形の案件（素材スタジオになる前の回は material_context.json が無い）。"""
    made = time.gmtime(time.time() - days * DAY)
    d = root / "output" / (time.strftime("%Y%m%d_", made) + seconds)
    (d / "images").mkdir(parents=True)
    (d / "thumbs").mkdir()
    (d / "images" / "one.png").write_bytes(b"generated-one" * 900)
    (d / "images" / "two.webp").write_bytes(b"generated-two" * 900)
    (d / "images" / "reference_1.png").write_bytes(b"staff reference")
    (d / "thumbs" / "one.webp").write_bytes(b"small")
    (d / "manuscript.txt").write_text(text, encoding="utf-8")
    store.save(d / "job.json", {"status": "completed", "title": "クリミアの回", "channel_id": "roshia"})
    store.save(d / "manifest.json", {"title": "クリミアの回", "rows": [{"no": 1, "sentence": "価格の話", "prompt": "地図を描く"}]})
    if not legacy:
        (d / "material_assets").mkdir()
        (d / "material_assets" / "mine.png").write_bytes(b"uploaded")
        (d / "material_assets" / "made.png").write_bytes(b"made" * 500)
        store.save(d / "material_library.json", {
            "revision": 3, "candidates": {"1": [{"origin": "upload", "filename": "material_assets/mine.png"},
                                                {"origin": "ai", "id": "x", "filename": "material_assets/made.png"}]},
            "selections": {"1": "x"}, "flags": {"1": "要修正"}, "history": [], "requests": {}, "display": {}})
    age(d, days - 1)
    return d


def age(d, days):
    then = time.time() - days * DAY
    for path in d.rglob("*"):
        if path.is_file():
            os.utime(path, (then, then))


@pytest.fixture()
def place(studio, monkeypatch):  # noqa: F811
    client, _, root = studio
    monkeypatch.setattr(rules, "PUBLIC", KEY.public_key().public_bytes_raw().hex())
    monkeypatch.setattr(app, "_deploy_guard", SimpleNamespace(
        lock=threading.RLock(), intake_open=lambda: True, _busy=lambda: False), raising=False)
    inner = lambda environ, start: (start("200 OK", []), [b"inner"])[1]  # noqa: E731
    return root, release_cleanup.ReleaseCleanup(inner, app, lambda: False), client


NOW = int(time.time())  # 何度頼んでも同じ公開日時になるように、1度だけ決める


def videos(spoken=None, **published):
    """{動画: 何日前に公開したか} を、字幕の印つきの一覧にする。"""
    text = {OTHER: "別の動画の字幕です。" * 60 + "森と湖の国の歩みを、三つの時代に分けてたどります。" * 20, **(spoken or {})}
    return [{"id": video, "channel": "russia", "published": NOW - int(days * DAY),
             "marks": rules.pack(rules.marks(rules.plain(text.get(video, SPOKEN))))} for video, days in published.items()]


def ask(entry, order, key=KEY, studio="sozai", age=0, tamper=False, method="POST"):  # noqa: F811
    proof, body = rules.seal(order, studio, time.time() - age)
    raw = json.dumps(proof).encode()
    stream, read = io.BytesIO(body + (b"x" if tamper else b"")), []
    if tamper:
        stream = io.BytesIO(body.replace(b"look", b"kool"))
    answer = {}
    out = b"".join(entry({"REQUEST_METHOD": method, "PATH_INFO": rules.PATH,
                          "HTTP_X_RELEASE_PROOF": base64.b64encode(key.sign(raw) + raw).decode(),
                          "wsgi.input": SimpleNamespace(read=lambda size: read.append(size) or stream.read(size))},
                         lambda status, headers: answer.update(status=status)))
    return answer["status"][:3], json.loads(out), read


def look(entry, listed, **extra):
    status, data, _ = ask(entry, {"mode": "look", "videos": listed, **extra})
    assert status == "200" and data["next"] is None
    return {row["job"]: row for row in data["rows"]}


def clean(entry, listed, jobs):
    status, data, _ = ask(entry, {"mode": "clean", "videos": listed, "jobs": jobs})
    assert status == "200" and data["next"] is None
    return {row["job"]: row for row in data["rows"]}


def test_only_a_signed_fresh_request_is_read(place):
    root, entry, client = place
    make(root, 60)
    order = {"mode": "look", "videos": videos(**{VIDEO: 40})}
    assert ask(entry, order)[0] == "200"
    for bad in (dict(key=Ed25519PrivateKey.generate()), dict(studio="narration"), dict(age=rules.FRESH + 5), dict(age=-900)):
        status, data, read = ask(entry, order, **bad)
        assert status == "403" and data == {"error": "forbidden"} and not read  # 本文は読みもしない
    assert ask(entry, order, tamper=True)[0] == "403"
    assert ask(entry, order, method="GET")[0] == "403"
    assert ask(entry, {"mode": "clean", "videos": videos(**{VIDEO: 40})})[0] == "403"  # 片付ける制作の名前が無い
    called = []
    assert b"".join(entry({"REQUEST_METHOD": "GET", "PATH_INFO": "/version"}, lambda *a: called.append(a))) == b"inner"


def test_look_tells_every_project_and_changes_nothing(place):
    root, entry, _ = place
    due = make(root, 60)
    waiting = make(root, 41, seconds="000001")
    age(waiting, 20)  # 公開から30日たっても、直してから30日たっていない
    after = make(root, 35, seconds="000002")
    trial = make(root, 40, seconds="000009")  # 公開したその日に、公開した原稿で作った試作
    other = make(root, 60, "まだ公開していない回の原稿です。北の港と鉄道の話を、これから順に説明していきます。" * 9, "000003")
    short = make(root, 60, "短い文です。", "000004")
    kept = make(root, 60, seconds="000005")
    history.write(history.archive_dir(kept) / (kept.name + ".keep"), b"keep")
    busy = make(root, 60, seconds="000006")
    store.save(busy / "job.json", {"status": "running"})
    blank = make(root, 60, seconds="000007")
    (blank / "manuscript.txt").unlink()
    broken = make(root, 60, seconds="000008")
    (broken / "job.json").write_bytes(b"{")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    rows = look(entry, videos(**{VIDEO: 40, OTHER: 45}))
    assert {row["state"] for row in rows.values()} == {"due", "waiting", "made_after", "no_video", "short", "kept", "busy", "no_script", "held"}
    assert rows[due.name]["state"] == "due" and rows[due.name]["video"] == VIDEO
    assert rows[due.name]["pictures"] == 3 and rows[due.name]["bytes"] >= 900 * 26 and rows[due.name]["overlap"] > .9
    assert rows[due.name]["title"] == "クリミアの回" and rows[due.name]["second"] < .2
    for d, state in ((waiting, "waiting"), (after, "made_after"), (trial, "made_after"), (other, "no_video"), (short, "short"),
                     (kept, "kept"), (busy, "busy"), (blank, "no_script"), (broken, "held")):
        assert rows[d.name]["state"] == state, d.name
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    # 30日たっていない公開・後からもう一度公開された物（総集編など）も待つ
    assert look(entry, videos(**{VIDEO: 29}))[due.name]["state"] == "waiting"
    assert look(entry, videos(**{VIDEO: 40, "Sou-shuu_01": 3}))[due.name]["state"] == "waiting"


def test_a_trial_of_a_released_script_stays_after_a_rerun(place):
    """公開した原稿で作った試作は、後から総集編や再公開が出て30日たっても、片付けない。"""
    root, entry, _ = place
    trial, made = make(root, 45), make(root, 70, seconds="000001")
    listed = videos(**{VIDEO: 60, "Sou-shuu_01": 35})
    rows = look(entry, listed)
    assert rows[trial.name]["state"] == "made_after" and rows[made.name]["state"] == "due"
    assert clean(entry, listed, {trial.name: "Sou-shuu_01"})[trial.name]["state"] == "made_after"
    assert (trial / "images" / "one.png").exists()


def test_a_partly_released_script_stays(place):
    """前編と後編をまとめた制作は、前編だけの公開では片付けない。後編に少し使った時も、後編の公開から30日待つ。"""
    root, entry, _ = place
    half = make(root, 60, SCRIPT[:700] + north())
    most = make(root, 60, SCRIPT + north(), "000001")
    row = look(entry, videos(**{VIDEO: 40}), note=True)[half.name]
    assert (row["state"], row["why"]) == ("held", "partial") and .5 <= row["overlap"] < .7
    assert not history.link_file(half).exists()  # 片付けない制作に、片付ける日は出さない
    assert clean(entry, videos(**{VIDEO: 40}), {half.name: VIDEO})[half.name]["why"] == "partial"
    assert (half / "images" / "one.png").exists()
    later = {OTHER: north() + SCRIPT[:120]}
    row = look(entry, videos(later, **{VIDEO: 40, OTHER: 5}))[most.name]
    assert row["state"] == "waiting" and row["overlap"] >= .7 and .3 <= row["second"] < .5
    assert abs(row["due"] - (NOW + 25 * DAY)) < 2 and row["video"] == VIDEO
    assert clean(entry, videos(later, **{VIDEO: 40, OTHER: 5}), {most.name: VIDEO})[most.name]["state"] == "waiting"
    assert look(entry, videos(later, **{VIDEO: 40, OTHER: 31}))[most.name]["state"] == "due"


def test_clean_removes_only_generated_pictures_of_named_projects(place):
    root, entry, client = place
    old, new = make(root, 60), make(root, 61, seconds="000001", legacy=False)
    untouched = make(root, 62, seconds="000002")
    listed = videos(**{VIDEO: 40, OTHER: 45})
    texts = {p: p.read_bytes() for d in (old, new) for p in d.rglob("*") if p.suffix in (".json", ".txt")}
    rows = clean(entry, listed, {old.name: VIDEO, new.name: VIDEO, "20200101_000000": VIDEO})
    assert rows[old.name]["state"] == rows[new.name]["state"] == "cleaned" and rows["20200101_000000"]["why"] == "unknown"
    assert rows[old.name]["pictures"] == 3 and rows[old.name]["freed"] >= 900 * 26 and rows[new.name]["pictures"] == 4
    left = {p.relative_to(d).as_posix() for d in (old, new) for p in d.rglob("*") if p.suffix in history.EXT}
    assert left == {"images/reference_1.png", "material_assets/mine.png"}  # 取り込んだ絵と参照の絵は残る
    assert all(p.read_bytes() == raw for p, raw in texts.items())
    assert (untouched / "images" / "one.png").exists() and not history.retired(untouched)
    record = history.read(history.marker(old))
    assert record["state"] == "done" and record["binding"]["video"] == VIDEO
    history.verify_snapshot((history.archive_dir(old) / (old.name + ".zip")).read_bytes(), record["text"])
    page = client.get("/production-history/" + old.name).text
    assert "動画の字幕で照合済み" in page and "以降に、作った絵を片付けます" not in page and "地図を描く" in page
    assert client.get("/progress/" + old.name).location.endswith("/production-history/" + old.name)
    listed_page = client.get("/materials?channel=russia").text
    assert untouched.name in listed_page and old.name not in listed_page
    assert clean(entry, listed, {old.name: VIDEO})[old.name]["state"] == "cleaned"
    assert look(entry, listed)[old.name] == {"job": old.name, "state": "cleaned"}
    # 古い流れの照合が後から来ても、同じ動画なら片付け済みとして終わる
    assert history.read(history.link_file(old))["video"] == VIDEO


def test_clean_checks_everything_again(place):
    root, entry, client = place
    d = make(root, 60)
    listed = videos(**{VIDEO: 40, OTHER: 45})
    picture = d / "images" / "one.png"
    assert clean(entry, listed, {d.name: OTHER})[d.name]["why"] == "changed"        # 一覧で見た動画と違う
    history.write(history.archive_dir(d) / (d.name + ".keep"), b"keep")              # 一覧の後で「残す」にした
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["state"] == "kept"
    (history.archive_dir(d) / (d.name + ".keep")).unlink()
    os.utime(d / "manifest.json")                                                    # 一覧の後で直した
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["state"] == "waiting"
    age(d, 59)
    app._deploy_guard._busy = lambda: True
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "busy"            # だれかが生成している
    app._deploy_guard._busy = lambda: False
    app._deploy_guard.intake_open = lambda: False
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "busy"            # 入れ替えの途中
    app._deploy_guard.intake_open = lambda: True
    studio_operations._RUNNING["op"] = "variant"
    try:
        assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "busy"
    finally:
        studio_operations._RUNNING.clear()
    material_routes.ACTIVE[d.name, "1"] = "op"
    try:
        assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "busy"
    finally:
        material_routes.ACTIVE.clear()
    (history.archive_dir(d) / "stop").write_text("")
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "protected"       # 全体の停止の印
    (history.archive_dir(d) / "stop").unlink()
    entry.read_only = lambda: True
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "protected"
    entry.read_only = lambda: False
    (d / "images" / ".half.tmp").write_bytes(b"")
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["state"] in ("waiting", "held")
    (d / "images" / ".half.tmp").unlink()
    assert picture.exists() and not history.retired(d)
    # 途中で失敗しても、鍵を握ったままにならない
    assert store.LOCK.acquire(blocking=False) and studio_operations._LOCK.acquire(blocking=False)
    store.LOCK.release()
    studio_operations._LOCK.release()
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["state"] == "cleaned" and not picture.exists()


def test_interrupted_cleanup_finishes_next_time(place, monkeypatch):
    root, entry, _ = place
    d, listed, unlink = make(root, 60), videos(**{VIDEO: 40}), Path.unlink
    with monkeypatch.context() as patch:
        def stop(path, *a, **k):
            if path.name == "two.webp":
                raise OSError("stop")
            return unlink(path, *a, **k)
        patch.setattr(Path, "unlink", stop)
        assert clean(entry, listed, {d.name: VIDEO})[d.name] == {"job": d.name, "state": "held", "why": "OSError"}
    assert history.read(history.marker(d))["state"] == "prepared" and not (d / "images" / "one.png").exists()
    # 縮めた絵のフォルダーを先に消すかどうかは、置き場所の並び順で変わる
    left = sum((d / name).exists() for name in ("images/two.webp", "thumbs/one.webp"))
    row = look(entry, listed)[d.name]
    assert row["state"] == "due" and row["pictures"] == left >= 1
    # 残りの絵が書き換わっていたら、消さずに見送る
    kept = (d / "images" / "two.webp").read_bytes()
    (d / "images" / "two.webp").write_bytes(b"replaced")
    age(d, 59)
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "changed"
    shutil.rmtree(history.archive_dir(d))
    (d / "images" / "two.webp").write_bytes(kept)
    age(d, 59)
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["state"] == "cleaned"
    assert not (d / "images" / "two.webp").exists()


def test_interrupted_cleanup_continues_after_a_restart(place, monkeypatch):
    """絵を消し切った直後に止まっても、再起動で装置の番号が変わっても、次の朝に続きから終わる。"""
    root, entry, _ = place
    d, listed, write = make(root, 60), videos(**{VIDEO: 40}), history.write
    with monkeypatch.context() as patch:
        def stop(path, data, *a, **k):
            if b'"done"' in data:
                raise OSError("stop")
            return write(path, data, *a, **k)
        patch.setattr(history, "write", stop)
        assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "OSError"
    record = history.read(history.marker(d))
    assert record["state"] == "prepared" and not (d / "images" / "one.png").exists()
    row = look(entry, listed)[d.name]
    assert row["state"] == "due" and row["pictures"] == 0
    row = clean(entry, listed, {d.name: VIDEO})[d.name]
    assert row["state"] == "cleaned" and row["pictures"] == 3 and history.read(history.marker(d))["state"] == "done"
    # 1枚も消していない所で止まり、再起動で装置の番号だけが変わった制作
    other, unlink = make(root, 60, seconds="000001"), Path.unlink
    with monkeypatch.context() as patch:
        def refuse(path, *a, **k):
            if path.suffix in history.EXT:
                raise OSError("stop")
            return unlink(path, *a, **k)
        patch.setattr(Path, "unlink", refuse)
        assert clean(entry, listed, {other.name: VIDEO})[other.name]["why"] == "OSError"
    record = history.read(history.marker(other))
    moved = dict(record, files={name: [stamp[0] + 1, *stamp[1:]] for name, stamp in record["files"].items()})
    # 文字の記録が違う時は、続きとみなさない
    history.write(history.marker(other), json.dumps(dict(moved, text=dict(record["text"], **{"job.json": "0" * 64}))).encode())
    assert clean(entry, listed, {other.name: VIDEO})[other.name]["why"] == "changed"
    history.write(history.marker(other), json.dumps(moved).encode())
    assert clean(entry, listed, {other.name: VIDEO})[other.name]["state"] == "cleaned"
    assert not (other / "images" / "one.png").exists()


def test_release_date_is_shown_before_cleanup(place):
    root, entry, client = place
    d = make(root, 30)
    look(entry, videos(**{VIDEO: 10}))
    assert not history.link_file(d).exists()
    rows = look(entry, videos(**{VIDEO: 10}), note=True)
    assert rows[d.name]["state"] == "waiting" and history.read(history.link_file(d))["source"] == "captions"
    stamp = history.link_file(d).stat().st_mtime_ns
    look(entry, videos(**{VIDEO: 10}), note=True)
    assert history.link_file(d).stat().st_mtime_ns == stamp  # 変わらなければ書き直さない
    day = time.strftime("%Y/%m/%d", time.gmtime(time.time() - 10 * DAY + 9 * 3600))
    due = time.strftime("%Y/%m/%d", time.gmtime(time.time() + 20 * DAY + 9 * 3600))
    for page in (client.get("/production-history/" + d.name).text, client.get("/materials/jobs/" + d.name).text):
        assert day in page and due + " 以降に、作った絵を" in page
    history.write(history.archive_dir(d) / (d.name + ".keep"), b"keep")
    assert "以降に、作った絵を" not in client.get("/production-history/" + d.name).text
    assert "公開済みです" not in client.get("/materials/jobs/" + d.name).text
    history.link_file(d).write_bytes(b"{")  # 記録が壊れていても、制作の画面は開く
    assert client.get("/materials/jobs/" + d.name).status_code == 200


def test_the_date_is_shown_even_when_the_card_already_told_the_video(place):
    """カードなどで先に結び付いていても、片付ける日は画面に出す。カードの番号は残す。"""
    root, entry, client = place
    d, listed = make(root, 30), videos(**{VIDEO: 10})
    for source in ("card", "document", "script"):
        before = dict(video=VIDEO, published=listed[0]["published"], card="AbcDE012", channel="russia", source=source, checked=1)
        history.write(history.link_file(d), json.dumps(before).encode())
        assert "以降に、作った絵を" not in client.get("/production-history/" + d.name).text
        look(entry, listed, note=True)
        after = history.read(history.link_file(d))
        assert after["source"] == "captions" and after["card"] == "AbcDE012" and after["video"] == VIDEO
        assert after["due"] + " 以降に、作った絵を" in client.get("/production-history/" + d.name).text


def test_another_binding_puts_both_on_hold(place):
    root, entry, _ = place
    d, listed = make(root, 60), videos(**{VIDEO: 40, OTHER: 45})
    link = dict(video=OTHER, published=listed[1]["published"], card="AbcDE012", channel="russia", source="card", checked=1)
    history.write(history.link_file(d), json.dumps(link).encode())
    assert look(entry, listed, note=True)[d.name]["why"] == "publication_conflict"
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["why"] == "publication_conflict"
    assert (d / "images" / "one.png").exists() and history.link_info(d)["conflict"]
    # 見出しだけの手がかりなら、字幕で分かった動画に直す
    history.write(history.link_file(d), json.dumps(dict(link, source="headings")).encode())
    assert clean(entry, listed, {d.name: VIDEO})[d.name]["state"] == "cleaned"
    assert history.read(history.link_file(d))["video"] == VIDEO


def test_long_lists_continue_from_where_they_stopped(place, monkeypatch):
    root, entry, _ = place
    names = [make(root, 60 + n).name for n in range(4)]
    ticks = iter(range(0, 9999, 20))
    walk = rules.walk
    monkeypatch.setattr(rules, "walk", lambda *a, **k: walk(*a, clock=lambda: next(ticks), **k))
    seen, after, calls = [], "", 0
    while after is not None:
        status, data, _ = ask(entry, {"mode": "look", "videos": videos(**{VIDEO: 40}), "after": after})
        seen += [row["job"] for row in data["rows"]]
        after, calls = data["next"], calls + 1
    assert seen == sorted(names) and calls > 1


def test_waiting_export_copies_are_removed_together(setup, monkeypatch):  # noqa: F811
    client, headers, v, gate, d, old, objects, sign = setup
    monkeypatch.setattr(rules, "PUBLIC", KEY.public_key().public_bytes_raw().hex())
    v.module.OUTPUT_DIR, v.module.studio_operations = v.root / "output", studio_operations
    (d / "manuscript.txt").write_text(SCRIPT, encoding="utf-8")
    folder, _ = submit(setup, False)
    copy = folder / old.stem
    assert copy.exists()
    age(d, 60)
    listed = videos(**{VIDEO: 40})
    for video in listed:
        video["published"] = int(time.mktime((2026, 8, 3, 0, 0, 0, 0, 0, 0)))
    entry = release_cleanup.ReleaseCleanup(None, v.module, lambda: False)
    row = clean(entry, listed, {d.name: VIDEO})[d.name]
    assert row["state"] == "cleaned", row
    assert not old.exists() and not copy.exists() and (folder / "receipt.gz").exists()
    v.cold.mkdir(exist_ok=True)


def test_the_live_service_needs_its_export_queue(place, monkeypatch):
    root, entry, _ = place
    d = make(root, 60)
    monkeypatch.setattr(vault, "current", None)
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-test")
    assert clean(entry, videos(**{VIDEO: 40}), {d.name: VIDEO})[d.name]["why"] == "vault"
    assert (d / "images" / "one.png").exists()
