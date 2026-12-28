"""Local-only checks for the manual revision-note batch."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import uuid
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import material_flag_review as review
import material_store as store
from test_materials import make_job, choose, studio

API="/api/material-jobs/sample/flag-review"
ACTOR="actor-a"


def change(d,no,action,**kw):
    return store.selection_change(d,dict(no=no,action=action,revision=store.load_library(d)["revision"],**kw))


def sample(root):
    d,_,candidate=make_job(root)
    for no in (1,2,3):
        change(d,no,"flag",note="メモ"+str(no))
    choose(d,candidate)
    change(d,3,"none")
    return d


def plan(doc,*numbers,batch=None):
    return dict(operation=uuid.uuid4().hex,version=doc["version"],reviewed=True,
                action="restore" if batch else "clear",**({"batch":batch} if batch else {"numbers":list(numbers)}))


def test_checked_only_history_undo_and_replay(studio):
    client,headers,root=studio
    d=sample(root)
    before=store.selection_hash(d)
    view=client.get(API)
    assert view.status_code==200 and "no-store" in view.headers["Cache-Control"]
    page=view.get_json()
    assert [r["no"] for r in page["items"] if not r["reason"]]==["1","3"]
    request=plan(page,"1","3")
    assert client.post(API,json=request).status_code==403
    doc=client.post(API,json=request,headers=headers).get_json()
    assert len(doc["history"])==1 and doc["history"][0]["can_restore"]
    assert [r["memo"] for r in doc["history"][0]["items"]]==["メモ1","メモ3"]
    assert not doc["items"][0]["reason"]
    assert store.load_library(d)["flags"]=={"2":"メモ2"}
    assert not store.handoff(d)["ready_for_editing"]
    assert client.post(API,json=request,headers=headers).get_json()==doc
    assert client.post(API,json=dict(request,numbers=["2"]),headers=headers).status_code==409
    assert store.selection_hash(d)!=before
    restore=plan(doc,batch=doc["history"][0]["batch"])
    again=client.post(API,json=restore,headers=headers).get_json()
    assert again["history"][0]["restored"]
    assert client.post(API,json=restore,headers=headers).get_json()==again
    assert store.selection_hash(d)==before
    ordinary=client.get(API.rsplit("/",1)[0]).get_json()
    assert ordinary["flag_history"] and "history" not in ordinary["library"]
    assert "メモ" not in str(again["history"][0]["batch"])


@pytest.mark.parametrize("bad",[[],["1","2"],["99"],["3","3"],["1",3],["2"],["1","../sample"]])
def test_refuses_entire_invalid_or_unresolved_set(tmp_path,bad):
    d=sample(tmp_path)
    orig=store.load_library(d)
    with pytest.raises(ValueError):
        review.apply(d,ACTOR,plan(review.preview(d,ACTOR),*bad))
    assert orig==store.load_library(d)


def test_never_overwrite_others_or_newer_memo(tmp_path):
    d=sample(tmp_path)
    p=plan(review.preview(d,ACTOR),"1","3")
    review.apply(d,ACTOR,p)
    for other in ("actor-b",):
        view=review.preview(d,other)
        assert not view["history"][0]["can_restore"]
        with pytest.raises(ValueError):
            review.apply(d,other,plan(view,batch=p["operation"]))
    change(d,3,"flag",note="新しいメモ")
    for state in ("new","cleared"):
        if state=="cleared":
            change(d,3,"unflag")
        before=store.load_library(d)
        view=review.preview(d,ACTOR)
        assert view["history"][0]["blocked"]==["3"]
        with pytest.raises(ValueError):
            review.apply(d,ACTOR,plan(view,batch=p["operation"]))
        assert store.load_library(d)==before


def test_commit_is_atomic_with_history(tmp_path,monkeypatch):
    d=sample(tmp_path)
    orig=store.load_library(d)
    p=plan(review.preview(d,ACTOR),"1","3")
    def fail(*args):
        raise OSError("no space")
    monkeypatch.setattr(store,"save",fail)
    with pytest.raises(OSError):
        review.apply(d,ACTOR,p)
    assert store.load_library(d)==orig


def test_stale_version_comment_and_file_changes_abort_all(tmp_path,monkeypatch):
    d=sample(tmp_path)
    p=plan(review.preview(d,ACTOR),"1","3")
    change(d,1,"flag",note="後の修正")
    with pytest.raises(ValueError):
        review.apply(d,ACTOR,p)
    assert len(store.load_library(d)["flags"])==3
    current=review.preview(d,ACTOR)
    fake=dict(revision=2,comments=[dict(id="a",no="3",withdrawn=False,parent_id=None,status="open")])
    with monkeypatch.context() as m:
        m.setattr(review.material_comments,"load",lambda d:fake)
        assert "未対応" in review.preview(d,ACTOR)["items"][2]["reason"]
        with pytest.raises(ValueError):
            review.apply(d,ACTOR,plan(current,"3"))
        with pytest.raises(ValueError):
            review.apply(d,ACTOR,plan(review.preview(d,ACTOR),"3"))
    monkeypatch.setattr(store,"known_digest",lambda path:"wrong")
    with pytest.raises(ValueError):
        review.apply(d,ACTOR,plan(current,"1","3"))
    assert len(store.load_library(d)["flags"])==3


def test_changed_during_verification_does_not_commit(tmp_path,monkeypatch):
    d=sample(tmp_path)
    p=plan(review.preview(d,ACTOR),"1","3")
    digest=store.known_digest
    def concurrent(path):
        change(d,3,"flag",note="別の変更")
        return digest(path)
    monkeypatch.setattr(store,"known_digest",concurrent)
    with pytest.raises(ValueError):
        review.apply(d,ACTOR,p)
    assert store.load_library(d)["flags"]=={"1":"メモ1","2":"メモ2","3":"別の変更"}


def test_racing_requests_and_unrelated_changes(tmp_path):
    d=sample(tmp_path)
    view=review.preview(d,ACTOR)
    def attempt(p):
        try:
            review.apply(d,ACTOR,p)
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(attempt,[plan(view,"3"),plan(view,"3")]))==1
    change(d,2,"flag",note="後から")
    latest=review.preview(d,ACTOR)
    assert len(latest["history"])==1
    review.apply(d,ACTOR,plan(latest,batch=latest["history"][0]["batch"]))
    assert store.load_library(d)["flags"]=={"1":"メモ1","2":"後から","3":"メモ3"}


def test_explicit_none_missing_hold_source_and_pending_image(tmp_path):
    d=sample(tmp_path)
    change(d,1,"clear")
    change(d,3,"hold")
    doc=review.preview(d,ACTOR)
    assert all(i["reason"] for i in doc["items"])
    with pytest.raises(ValueError):
        review.apply(d,ACTOR,dict(plan(doc,"1"),reviewed=False))


def test_job_and_user_are_bound(tmp_path):
    d=sample(tmp_path)
    p=plan(review.preview(d,ACTOR),"1")
    with pytest.raises(ValueError):
        review.apply(d,"actor-b",p)
    with pytest.raises(ValueError):
        review.apply(d,"",p)


def exported_notes(client, headers):
    import csv
    import io
    import json
    import zipfile
    data = client.get("/api/material-jobs/sample/handoff").get_json()
    expected = {"revision": data["material_revision"], "selection_hash": data["selection_hash"]}
    r = client.post("/api/material-jobs/sample/export", json=expected, headers=headers)
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.data)) as archive:
        notes = [row["要修正メモ"] for row in csv.DictReader(io.StringIO(archive.read("採用素材.csv").decode("utf-8-sig")))]
        payload = json.loads(archive.read("material-handoff.json"))
        assert not payload["approval"]["video_approved"]
        return notes, payload["selection_hash"]


def test_explicit_review_controls_real_csv_and_undo(studio):
    client, headers, root = studio
    d, _, candidate = make_job(root)
    choose(d, candidate)
    change(d, 3, "none")
    change(d, 3, "flag", note="手動")
    rows = store.source_rows(d)
    for no, row in enumerate(rows, 1):
        row["verify_reason"] = "見直し" + str(no)
    store.save(d / "rows_progress.json", {"rows": rows})
    original = store.load_library(d)
    before, old_hash = exported_notes(client, headers)
    assert before == ["見直し1", "見直し2", "手動"]
    doc = client.get(API).get_json()
    assert "見直し3" in doc["items"][2]["flag"] and "手動" in doc["items"][2]["flag"]
    clear = plan(doc, "1", "3")
    changed = client.post(API, json=clear, headers=headers).get_json()
    assert not changed["items"][0]["reason"]
    notes, new_hash = exported_notes(client, headers)
    assert notes == ["", "見直し2", ""] and new_hash != old_hash
    assert store.load_library(d)["selections"] == original["selections"]
    assert store.source_rows(d) == rows
    second = plan(changed, "2")
    changed = client.post(API, json=second, headers=headers).get_json()
    assert exported_notes(client, headers)[0] == ["", "", ""]
    for batch in (second, clear):
        changed = client.post(API, json=plan(changed, batch=batch["operation"]), headers=headers).get_json()
    assert exported_notes(client, headers) == (before, old_hash)


def test_review_does_not_hide_new_source_or_damaged_job(studio):
    client, headers, root = studio
    d, _, candidate = make_job(root)
    choose(d, candidate)
    rows = store.source_rows(d)
    rows[0]["verify_reason"] = "確認事項"
    rows[2]["error"] = "未解決"
    store.save(d / "rows_progress.json", {"rows": rows})
    detail = client.get("/api/material-jobs/sample").get_json()
    assert detail["has_export_notes"] and not detail["library"]["flags"]
    doc = client.get(API).get_json()
    assert "エラー" in doc["items"][1]["reason"]
    clear = plan(doc, "1")
    client.post(API, json=clear, headers=headers)
    assert exported_notes(client, headers)[0] == ["", "", "未解決"]
    rows[0]["verify_reason"] = "新しい指摘"
    store.save(d / "rows_progress.json", {"rows": rows})
    doc = client.get(API).get_json()
    assert not doc["history"][0]["can_restore"]
    assert exported_notes(client, headers)[0] == ["新しい指摘", "", "未解決"]


def test_verified_operator_and_channel_boundary(monkeypatch, studio):
    from test_channel_access import EDITOR, STAFF, URL, _Keys, login, ca, access
    client, headers, root = studio
    d = sample(root)
    monkeypatch.setenv("CF_ACCESS_AUD", "studio")
    monkeypatch.setattr(ca, "_jwks", lambda team: _Keys())
    monkeypatch.setitem(access._SEEN, "path", "")
    access.save(root, {access.person(EDITOR): {"russia"}})
    with client.session_transaction(base_url=URL) as session:
        session["authenticated"], session["material_csrf"] = True, "offline-token"
    def request(user, data=None):
        return client.open(API, base_url=URL, method="GET" if data is None else "POST",
                           headers={**headers, **login(user)}, json=data)
    first = request(STAFF).get_json()
    change_set = plan(first, "1")
    assert request(EDITOR).status_code in (403, 404)
    assert request(EDITOR, change_set).status_code in (403, 404)
    assert request("second@example.com", change_set).status_code == 409
    assert len(store.load_library(d)["flags"]) == 3
    assert request(STAFF, change_set).status_code == 200
    other = request("second@example.com").get_json()
    assert not other["history"][0]["can_restore"]
    assert request("second@example.com", plan(other, batch=change_set["operation"])).status_code == 409
    own = request(STAFF).get_json()
    assert own["history"][0]["can_restore"]
    assert request(STAFF, plan(own, batch=change_set["operation"])).status_code == 200
