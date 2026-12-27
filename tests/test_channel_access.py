"""受け持ちのチャンネルだけに絞った人に、ほかのチャンネルの物が1つも開かないこと（2026-12-26）。"""
import json
import re
import sys
import time
from io import BytesIO
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as appmod
import channel_access as access
import cloudflare_access as ca
import material_store as store
import studio_operations

URL = "https://sozai.apprendre.jp"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EDITOR, STAFF = "editor@example.com", "staff@example.com"
OURS, THEIRS = "20261226_010101_aaaaaa", "20261226_020202_bbbbbb"
SECRET = "学び直しの未公開の題"


class _Keys:
    def get_signing_key_from_jwt(self, _token):
        return type("K", (), {"key": KEY.public_key()})()


def login(email):
    now = int(time.time())
    return {ca.HEADER: jwt.encode({"email": email, "aud": ["studio"], "iss": ca.DEFAULT_TEAM, "iat": now, "exp": now + 600},
                                  KEY, algorithm="RS256")}


def make(root, job_id, channel, title, status="completed"):
    folder = root / "output" / job_id
    (folder / "images").mkdir(parents=True)
    ch = store.CHANNELS[channel]
    project = store.create_project(root, channel, title, {})
    Image.new("RGB", (64, 36), "red").save(folder / "images" / "1.png")
    rows = [{"no": 1, "sentence": title + "の文", "filename": "1.png", "route": "illustration"}]
    store.save(folder / "job.json", {"job_id": job_id, "channel_id": ch["source_id"], "title": title, "status": status,
                                     "message": "", "updated_at": store.now()})
    store.save(folder / "manifest.json", {"channel_id": ch["source_id"], "title": title, "rows": rows, "total_sentences": 1})
    (folder / "manuscript.txt").write_text(title, encoding="utf-8")
    store.bind_job(root, folder, project)
    return project["project_id"]


@pytest.fixture()
def studio(monkeypatch, tmp_path):
    monkeypatch.setenv("CF_ACCESS_AUD", "studio")
    monkeypatch.setattr(ca, "_jwks", lambda team: _Keys())
    monkeypatch.setattr(appmod, "APP_PASSWORD", "test-password")
    monkeypatch.setattr(appmod, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setitem(access._SEEN, "path", "")
    access._JOBS.clear()
    appmod.app.config["TESTING"] = True
    ours = make(tmp_path, OURS, "russia", "ロシアの題")
    theirs = make(tmp_path, THEIRS, "otona", SECRET)
    access.save(tmp_path, {access.person(EDITOR): {"russia"}})

    def call(path, method="GET", who=EDITOR, **kw):
        client = appmod.app.test_client()
        with client.session_transaction(base_url=URL) as session:
            session["authenticated"], session["material_csrf"] = True, "csrf"
        headers = {**login(who), "X-Material-CSRF": "csrf", **kw.pop("headers", {})}
        return client.open(path, method=method, base_url=URL, headers=headers, **kw)
    call.root, call.ours, call.theirs = tmp_path, ours, theirs
    return call


def paths(job_id, project_id):
    """番号の付いた入口の全部（あとから足した入口も、自動でここに入る）。"""
    fill = {"job_id": job_id, "record_id": job_id, "project_id": project_id, "no": 1, "chapter_index": 0, "block_index": 0,
            "filename": "1.png", "candidate_id": "x", "comment_id": "x"}
    for rule in appmod.app.url_map.iter_rules():
        if rule.arguments & {"job_id", "record_id", "project_id"}:
            path = re.sub(r"<(?:\w+:)?(\w+)>", lambda m: str(fill[m.group(1)]), rule.rule)
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                yield path, method


@pytest.mark.parametrize("who", [EDITOR, STAFF])
def test_help_opens_a_fixed_tutorial_without_a_job_or_channel(studio, who):
    for path in ("/materials?channel=russia", "/materials/jobs/" + OURS):
        response = studio(path, who=who)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        link = re.search(r'<a class="studio-howto"[^>]+>.*?</a>', html, re.S)
        assert link and "使い方" in link[0]
        assert 'href="https://keizai-sentence-tool-kouta.onrender.com/howto"' in link[0]
        assert 'target="_blank"' in link[0] and 'rel="noopener noreferrer"' in link[0]


def test_every_numbered_entry_of_another_channel_is_refused(studio):
    checked = list(paths(THEIRS, studio.theirs))
    assert len(checked) > 45
    for path, method in checked:
        response = studio(path, method)
        assert response.status_code == 403, (method, path, response.status_code)
        assert SECRET not in response.get_data(as_text=True)
        assert "no-store" in response.headers["Cache-Control"]
    assert (studio.root / "output" / THEIRS / "manifest.json").exists()


def test_own_channel_and_other_staff_keep_every_reading_entry(studio):
    for who, job_id, project_id in ((EDITOR, OURS, studio.ours), (STAFF, THEIRS, studio.theirs)):
        for path, method in paths(job_id, project_id):
            if method == "GET":
                assert studio(path, method, who).status_code != 403, (who, path)
    assert "ロシアの題" in studio("/materials/jobs/" + OURS).get_data(as_text=True)
    assert SECRET in studio("/materials/jobs/" + THEIRS, who=STAFF).get_data(as_text=True)


def test_unnumbered_entries_are_closed_unless_listed(studio):
    rules = [r for r in appmod.app.url_map.iter_rules() if not r.arguments]
    known = access.OPEN | access.ALWAYS
    closed = [r for r in rules if r.endpoint not in known]
    assert {r.endpoint for r in closed} == {"key_attribution"}  # 入口を足した時は、絞った人に開くかをここで決める
    for rule in closed:
        assert studio(rule.rule).status_code == 403


@pytest.mark.parametrize("path", ["/materials?channel=otona", "/?channel_id=otona", "/scene-fix?channel_id=keizai",
    "/materials/diagram?channel=economy", "/materials/diagram/history?channel=success", "/materials/guide?channel=china",
    "/materials?channel=russia&channel=otona", "/materials/diagram?channel=russia&from=" + THEIRS,
    "/compare?jobs=" + OURS + "," + THEIRS, "/api/material-trello-source?channel=otona&card=abcdefgh",
    "/api/material-trello-source?card=abcdefgh"])
def test_choosing_another_channel_by_hand_is_refused(studio, path):
    assert studio(path).status_code == 403


def test_project_number_of_another_channel_is_refused_in_queries(studio):
    for path in ("/?project_id=", "/?channel_id=roshia&project_id=", "/materials?channel=russia&project_id=",
                 "/materials/diagram?channel=russia&project_id="):
        assert studio(path + studio.theirs).status_code == 403
        assert studio(path + studio.ours, follow_redirects=True).status_code == 200


@pytest.mark.parametrize("path,target", [("/materials", "/materials?channel=russia"), ("/", "/?channel_id=roshia"),
    ("/scene-fix", "/scene-fix?channel_id=roshia"),
    ("/materials?trello=https://trello.com/c/abcdefgh", "/materials?channel=russia&trello=https%3A%2F%2Ftrello.com%2Fc%2Fabcdefgh")])
def test_opening_without_a_channel_goes_to_the_own_channel(studio, path, target):
    response = studio(path)
    assert response.status_code == 302 and response.headers["Location"] == target
    assert studio(path, who=STAFF).status_code == 200


@pytest.mark.parametrize("path", ["/materials?channel=russia", "/?channel_id=roshia", "/scene-fix?channel_id=roshia",
    "/compare", "/production-history", "/materials/guide?channel=russia", "/materials/guide", "/materials/diagram?channel=russia",
    "/materials/diagram/history?channel=russia", "/materials/diagram/history", "/api/material-generation-board"])
def test_pages_with_lists_show_only_the_own_channel(studio, path):
    response = studio(path)
    text = response.get_data(as_text=True)
    assert response.status_code == 200
    assert SECRET not in text and THEIRS not in text
    for link in ("channel=otona", "channel=economy", "channel=success", "channel=china", "/settings/api-usage"):
        assert link not in text, link


def test_lists_still_show_everything_to_other_staff(studio):
    assert SECRET in studio("/production-history", who=STAFF).get_data(as_text=True)
    assert SECRET in studio("/compare", who=STAFF).get_data(as_text=True)
    home = studio("/materials?channel=russia", who=STAFF).get_data(as_text=True)
    assert "channel=otona" in home and "/settings/api-usage" in home


def test_board_keeps_the_order_but_hides_other_titles(studio, monkeypatch):
    waiting = f"順番待ち: いま「{SECRET}」（だれかさん）を作成中。前に 1 件。終わりしだい自動で始まります"
    for job_id, creator, message in ((THEIRS, "だれか", "場面 3「" + SECRET + "」"), (OURS, "わたし", waiting)):
        state = store.read(appmod.OUTPUT_DIR / job_id / "job.json")
        store.save(appmod.OUTPUT_DIR / job_id / "job.json", dict(state, creator=creator, message=message, percent=40))
    monkeypatch.setitem(appmod._RUNNING, "job_id", THEIRS)
    monkeypatch.setattr(appmod, "_QUEUE", [OURS])
    board = studio("/api/material-generation-board").get_json()
    assert board["running"]["title"] == access.OTHER and board["running"]["percent"] == 40
    assert board["waiting"][0]["title"] == "ロシアの題"
    for page in ("/materials?channel=russia", "/?channel_id=roshia"):
        text = studio(page).get_data(as_text=True)
        assert access.OTHER in text and 'href="/progress/' + THEIRS not in text
    assert board["waiting"][0]["message"] == "順番待ち: いま別の回を作成中。前に 1 件。終わりしだい自動で始まります"
    for path in ("/api/material-generation-board", "/api/status/" + OURS, "/materials?channel=russia", "/?channel_id=roshia",
                 "/progress/" + OURS, "/materials/diagram?channel=russia", "/production-history/" + OURS):
        response = studio(path)
        shown = json.dumps(response.get_json(), ensure_ascii=False) if response.is_json else response.get_data(as_text=True)
        assert response.status_code == 200 and SECRET not in shown and "だれか" not in shown, path
    assert studio("/api/material-generation-board", who=STAFF).get_json()["running"]["title"] == SECRET


@pytest.mark.parametrize("path", ["/start", "/api/scene-fix"])
@pytest.mark.parametrize("channel", [None, "", "otona", "default", ["roshia", "otona"], "russia"])
def test_generation_cannot_start_in_another_channel(studio, monkeypatch, path, channel):
    monkeypatch.setattr(appmod, "_start_job", lambda key: pytest.fail("始めてはいけない"))
    data = {"sentence": "確かめる文です。", "manuscript": "原稿"}
    if channel is not None:
        data["channel_id"] = channel
    assert studio(path, "POST", data=data).status_code == 403
    assert studio(path, "POST", data={"channel_id": "roshia", "project_id": studio.theirs}).status_code == 403


def test_starting_in_the_own_channel_receives_the_whole_form(studio, monkeypatch):
    seen = {}

    def started(key):
        from flask import jsonify, request
        seen.update(channel=request.form["channel_id"], file=request.files["manuscript"].read())
        return jsonify(job_id=OURS)
    monkeypatch.setattr(appmod, "_start_job", started)
    data = {"channel_id": "roshia", "manuscript": (BytesIO("原稿".encode()), "m.txt")}
    assert studio("/start", "POST", data=data, content_type="multipart/form-data").status_code == 200
    assert seen == {"channel": "roshia", "file": "原稿".encode()}


def test_background_operation_keeps_the_body_and_its_result_stays_inside(studio, monkeypatch):
    captured = {}
    monkeypatch.setattr(studio_operations, "_run", lambda module, record, sent: captured.update(sent, record=record))
    op = "operation-1234567890"
    headers = {studio_operations.ASYNC_HEADER: "1", studio_operations.ID_HEADER: op}
    response = studio("/api/scene-fix", "POST", data={"channel_id": "roshia", "sentence": "寒い冬の文"}, headers=headers)
    assert response.status_code == 202
    for _ in range(100):
        if "body" in captured:
            break
        time.sleep(0.02)
    assert "roshia" in captured["body"].decode()
    done = {"id": op, "kind": "scene_fix", "status": "done", "result": {"status": 200, "body": {"ok": True, "channel_id": "otona", "t": SECRET}}}
    monkeypatch.setattr(studio_operations, "_read", lambda module, op_id: done)
    studio_operations._RUNNING.pop(op, None)
    assert captured["record"]["channel_id"] == "roshia"
    assert studio("/api/operations/" + op).status_code == 403  # だれの物か分からない記録は見せない
    assert studio("/api/operations/" + op, who=STAFF).status_code == 200
    done["channel_id"] = "otona"
    assert studio("/api/operations/" + op).status_code == 403
    monkeypatch.setitem(studio_operations._UNSAVED, op, done)  # 結果の保存に失敗した時も同じ
    monkeypatch.setattr(studio_operations, "_read", lambda module, op_id: None)
    assert studio("/api/operations/" + op).status_code == 403
    done["channel_id"] = "roshia"
    assert studio("/api/operations/" + op).status_code == 200
    done.update(kind="variant", job_id=THEIRS)
    assert studio("/api/operations/" + op).status_code == 403


def test_new_project_only_in_the_own_channel(studio):
    for body in ({"title": "x"}, {"channel_id": "otona", "title": "x"}, {"channel_id": ["russia"], "title": "x"}, [], None):
        assert studio("/api/material-projects", "POST", json=body).status_code == 403
    made = studio("/api/material-projects", "POST", json={"channel_id": "russia", "title": "新しい回"})
    assert made.status_code == 200 and made.get_json()["project"]["channel_id"] == "russia"


def test_missing_mixed_or_broken_records_are_refused(studio):
    folder = appmod.OUTPUT_DIR / OURS
    assert studio("/progress/20261226_030303_cccccc").status_code == 403
    context = store.read(folder / "material_context.json")
    store.save(folder / "material_context.json", dict(context, channel_id="otona"))
    assert studio("/materials/jobs/" + OURS).status_code == 403
    (folder / "material_context.json").write_text("{broken", encoding="utf-8")
    assert studio("/materials/jobs/" + OURS).status_code == 403
    store.save(folder / "material_context.json", context)
    assert studio("/materials/jobs/" + OURS).status_code == 200


def test_limits_file_damage_does_not_open_the_studio(studio, monkeypatch):
    path = studio.root / access.FILE
    assert studio("/materials?channel=otona").status_code == 403
    path.write_text("{broken", encoding="utf-8")
    assert studio("/materials?channel=otona").status_code == 403  # 前に読めた中身で続ける
    path.unlink()
    assert studio("/materials?channel=otona").status_code == 403
    path.write_text("{broken", encoding="utf-8")
    monkeypatch.setitem(access._SEEN, "path", "")  # 入れ替え直後
    assert studio("/materials?channel=otona").status_code == 503
    assert studio("/materials", who=STAFF).status_code == 503
    assert appmod.app.test_client().get("/version", base_url=URL).get_json()["channel_limited_people"] is None
    access.save(studio.root, {access.person(EDITOR): {"russia"}})
    assert studio("/materials", who=STAFF).status_code == 200
    assert appmod.app.test_client().get("/version", base_url=URL).get_json()["channel_limited_people"] == 1


def test_nobody_is_limited_without_a_file(studio, monkeypatch):
    (studio.root / access.FILE).unlink()
    monkeypatch.setitem(access._SEEN, "path", "")
    assert studio("/materials?channel=otona").status_code == 200


def test_the_refusal_page_leads_back_to_the_own_channel(studio):
    text = studio("/settings/api-usage").get_data(as_text=True)
    assert "ロシア解体新書" in text and 'href="/materials?channel=russia"' in text


def test_the_file_never_holds_an_address_and_rejects_unknown_channels(studio):
    assert "@" not in (studio.root / access.FILE).read_text(encoding="utf-8")
    for bad in ({EDITOR: {"russia"}}, {access.person(EDITOR): {"roshia"}}, {access.person(EDITOR): set()}):
        with pytest.raises(ValueError):
            access.save(studio.root, bad)
    assert access.people(studio.root) == {access.person(EDITOR): frozenset({"russia"})}


def test_a_trial_project_number_does_not_open_every_channel(studio):
    trial = store.create_project(studio.root, "russia", "試しの案件", {})
    store.save(store.project_file(studio.root, trial["project_id"]), dict(store.read(store.project_file(studio.root, trial["project_id"])), trial=True))
    for path in ("/?project_id=" + trial["project_id"], "/?project_id=" + studio.ours):
        first = studio(path)
        assert first.status_code == 302 and "channel_id=roshia" in first.headers["Location"], path
        text = studio(first.headers["Location"]).get_data(as_text=True)
        assert SECRET not in text and "大人の学び直し" not in text, path


def test_own_records_do_not_leak_the_title_that_was_running(studio):
    folder = appmod.OUTPUT_DIR / OURS
    store.save(folder / "job.json", dict(store.read(folder / "job.json"), message="順番待ち: いま「" + SECRET + "」を作成中。"))
    for name in ("job.json", "manifest.json", "manuscript.txt", "images/../job.json", "images/%2e%2e/job.json", "./job.json"):
        assert studio("/results/" + OURS + "/" + name).status_code == 404, name
    assert studio("/results/" + OURS + "/images/1.png").status_code == 200
    assert studio("/results/" + OURS + "/job.json", who=STAFF).status_code == 200
    with appmod.app.test_request_context():
        from flask import g
        g.own_channels = frozenset({"russia"})
        assert access.plain("順番待ち: いま「題の\n続き」（だれ\nかさん）を作成中。前に") == "順番待ち: いま別の回を作成中。前に"
        assert access.plain("順番待ち: いま「とても長い題が途中で") == "順番待ち: いま別の回を作成中。"


def test_a_login_that_expires_between_the_two_checks_opens_nothing(studio, monkeypatch):
    answers = iter([EDITOR, "", EDITOR, ""])
    monkeypatch.setattr(ca, "verified_email", lambda headers, **kw: next(answers))
    response = studio("/api/manifest/" + THEIRS)
    assert response.status_code == 401 and SECRET not in response.get_data(as_text=True)
    assert studio("/api/manifest/" + OURS).status_code == 401


def test_stopped_jobs_of_others_do_not_push_out_the_own_one(studio, monkeypatch):
    import restart_followup
    monkeypatch.setitem(restart_followup._cache, "key", None)
    for number, job_id in enumerate([OURS] + ["20261226_04040%d_eeeee%d" % (n, n) for n in range(6)]):
        if job_id != OURS:
            make(studio.root, job_id, "otona", SECRET)
        folder = appmod.OUTPUT_DIR / job_id
        (folder / "manifest.json").unlink()
        at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 600 + number))
        store.save(folder / "job.json", dict(store.read(folder / "job.json"), status="interrupted", updated_at=at))
        appmod._jobs.pop(job_id, None)
    stopped = studio("/api/material-generation-board").get_json()["stopped"]
    assert [row["id"] for row in stopped] == [OURS]
    assert len(studio("/api/material-generation-board", who=STAFF).get_json()["stopped"]) == 5


def test_records_that_disagree_never_show_the_other_title(studio):
    folder = appmod.OUTPUT_DIR / THEIRS
    for name, path in (("material_context.json", "/materials?channel=russia"), ("manifest.json", "/?channel_id=roshia")):
        kept = store.read(folder / name)
        store.save(folder / name, dict(kept, channel_id="russia" if name.startswith("material") else "roshia"))
        text = studio(path).get_data(as_text=True)
        assert SECRET not in text and "ロシアの題" in text, name
        store.save(folder / name, kept)
    project = store.project_file(studio.root, studio.ours)
    store.save(project, dict(store.read(project), jobs=[OURS, THEIRS]))
    jobs = studio("/api/material-projects/" + studio.ours).get_json()["jobs"]
    assert len(jobs) == 1 and SECRET not in json.dumps(jobs, ensure_ascii=False)


def test_a_repeated_start_key_does_not_return_a_job_of_others(studio, monkeypatch):
    key = "start-key-1234567890"
    monkeypatch.setitem(appmod._STARTED, key, THEIRS)
    body = {"channel_id": "roshia", "start_key": key}
    refused = studio("/start", "POST", data=body)
    assert refused.status_code == 409 and THEIRS not in refused.get_data(as_text=True)
    assert studio("/start", "POST", data=body, who=STAFF).get_json()["job_id"] == THEIRS


def test_the_notice_to_a_room_names_only_its_own_channel():
    state = {"status": "completed", "channel_id": "roshia", "title": "ロシアの題"}
    names = {key: appmod.get_channel(key)["name"] for key in ("roshia", "otona")}
    other = appmod._job_done_message(OURS, state, [], {"title": SECRET, "creator": "だれか", "channel": names["otona"]})
    assert SECRET not in other and "だれか" not in other and "次の回を始めます" in other
    assert "次の題" in appmod._job_done_message(OURS, state, [], {"title": "次の題", "channel": names["roshia"]})


def test_thumbnails_are_never_kept_on_the_way(studio):
    header = studio("/thumb/" + OURS + "/1.png").headers["Cache-Control"]
    assert "private" in header and "public" not in header and "max-age=300" in header


def test_the_tool_refuses_a_place_that_is_not_read(studio):
    import subprocess
    tool = [sys.executable, "-X", "utf8", access.__file__, "--root"]
    wrong = subprocess.run([*tool, str(studio.root / "output"), "add", "a" * 64, "russia"], capture_output=True)
    assert wrong.returncode != 0 and not (studio.root / "output" / access.FILE).exists()
    assert subprocess.run([*tool, str(studio.root), "add", "a" * 64, "russia"], capture_output=True).returncode == 0
    assert len(access.people(studio.root)) == 2
