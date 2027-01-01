"""最初に描いた絵を、そのまま採用できた割合（first_use）。作り物の記録だけで確かめる。"""
from datetime import datetime, timedelta, timezone

import pytest

import app as appmod
import first_use
import material_history
import material_store as store
from test_materials import choose, make_job, studio  # noqa: F401

START = datetime(2026, 12, 20, tzinfo=timezone.utc)


def library(candidates, selections, clicks=None):
    """clicks は [(開始からの秒, 場面, 採用した絵)]。無ければ、場面の順に2分おきに選んだことにする。"""
    clicks = clicks if clicks is not None else [(120 * i, no, cid) for i, (no, cid) in enumerate(selections.items())]
    return {"schema_version": 1, "revision": 9, "candidates": candidates, "selections": selections, "display": {}, "flags": {},
            "requests": {}, "updated_at": "2026-12-31T00:00:00+00:00",
            "history": [{"at": (START + timedelta(seconds=at)).isoformat(), "action": "select", "no": no, "candidate_id": cid}
                        for at, no, cid in clicks]}


def finished(root, name, *, same=0, fixed=0, other=0, none=0, scenes=0, added=0, gap=120, channel="keizai", title="", **state):
    """採用まで終わった回。最初の絵がある場面を、種類ごとに指定の数だけ作る。"""
    kinds = ["same"] * same + ["fixed"] * fixed + ["other"] * other + ["none"] * none
    candidates, selections = {}, {}
    for no, kind in enumerate(kinds + ["added"] * added, 1):
        first, later = {"id": f"{no}-a", "label": "生成した素材"}, {"id": f"{no}-b", "label": "追加の候補", "parent_id": None}
        candidates[str(no)] = [later] if kind == "added" else [first, later]
        if kind == "fixed":
            later.update(label="手直し案", parent_id=first["id"])
        if kind != "none":
            selections[str(no)] = first["id"] if kind == "same" else later["id"]
    d = root / "output" / name
    d.mkdir()
    store.save(d / "job.json", {"status": "completed", "channel_id": channel, "title_override": title or name + "の回", **state})
    store.save(d / "rows_progress.json", {"rows": [{"no": no} for no in range(1, max(scenes, len(candidates)) + 1)]})
    store.save(d / "material_library.json", library(candidates, selections, [
        (gap * i, no, cid) for i, (no, cid) in enumerate(selections.items())]))
    return d


def use_of(channel="economy"):
    return material_history.index(appmod, channel)["first_use"]


def test_each_scene_counts_once_by_where_the_adopted_picture_came_from():
    first = {"label": "生成した素材"}
    scenes = {
        # 最初の絵そのまま（札の無い写真・図解の2案目も、最初に作った絵）
        "1": ("a", [dict(first, id="a")]),
        "2": ("plain", [{"id": "plain", "label": "札なしの写真"}, dict(first, id="b")]),
        "3": ("v2", [{"id": "v1", "label": "図解・第1案"}, {"id": "v2", "label": "イメージ画像・第2案"}]),
        # 最初の絵から直した絵（直しを重ねた・左右を入れ替えた）
        "4": ("e2", [dict(first, id="c"), {"id": "e1", "label": "手直し案", "parent_id": "c"},
                     {"id": "e2", "label": "部分修正案", "parent_id": "e1"}]),
        "5": ("f", [dict(first, id="d"), {"id": "f", "label": "左右反転", "parent_id": "d"}]),
        # 最初の絵とは別の絵（描き足し・取り込み・取り込んだ絵の直し・別の場面の絵・親をたどると輪になる壊れた記録）
        "6": ("g", [dict(first, id="h"), {"id": "g", "label": "追加の候補", "parent_id": None}]),
        "7": ("u", [dict(first, id="i"), {"id": "u", "label": "取り込んだ候補"}]),
        "8": ("u2", [dict(first, id="j"), {"id": "u1", "label": "取り込んだ元画像"}, {"id": "u2", "label": "写真の加工案", "parent_id": "u1"}]),
        "9": ("r", [dict(first, id="k"), {"id": "r", "label": "場面1の画像", "parent_id": "a"}]),
        "10": ("y", [dict(first, id="l"), {"id": "x", "parent_id": "y"}, {"id": "y", "parent_id": "x"}]),
        # 採用していない。はじめは絵が無かった場面は、後から付けても数えない
        "11": (None, [dict(first, id="m")]),
        "12": ("n", [{"id": "n", "label": "追加の候補"}]),
        "13": (None, []),
    }
    got = first_use.count([{"no": int(no)} for no in scenes], library(
        {no: items for no, (_, items) in scenes.items()}, {no: picked for no, (picked, _) in scenes.items() if picked}))
    assert got == dict(scenes=13, first=11, same=3, fixed=2, other=5, none=1, chosen=10, hurried=False)


def test_a_scene_redrawn_from_the_progress_page_counts_as_corrected():
    """作り直した絵も「生成した素材」の名前で並ぶ。最初の絵は、作り直す前の方。"""
    made, before = {"label": "生成した素材"}, {"label": "作り直す前の素材"}
    scenes = {"1": ("new", [dict(before, id="old"), dict(made, id="new")]),   # 素材選びを開く前に作り直した
              "2": ("old", [dict(before, id="old"), dict(made, id="new")]),   # 作り直したが、前の絵に戻した
              "3": ("new", [dict(made, id="old"), dict(made, id="new")]),     # 素材選びを開いた後に作り直した
              "4": ("old", [dict(made, id="old"), dict(made, id="new")]),
              "5": ("third", [dict(before, id="old"), dict(before, id="new"), dict(made, id="third")]),  # 2回作り直した
              "6": ("edit", [dict(before, id="old"), dict(made, id="new"), {"id": "edit", "label": "手直し案", "parent_id": "new"}])}
    got = first_use.count([{"no": no} for no in scenes], library(
        {no: items for no, (_, items) in scenes.items()}, {no: picked for no, (picked, _) in scenes.items()}))
    assert (got["first"], got["same"], got["fixed"], got["other"]) == (6, 2, 4, 0)


def test_the_page_shows_the_same_numbers_as_the_hand_count(studio):  # noqa: F811
    """2027-01-01 に手で数えた3つの回と、同じ件数の記録。"""
    client, _, root = studio
    finished(root, "20261225_073858_047dae", same=98, fixed=9, other=86, none=89, scenes=287, title="予想の回")
    finished(root, "20261211_084029_3b95fb", same=12, fixed=66, other=62, none=1, added=111, scenes=265, title="税の回")
    finished(root, "20261022_011119_f66750", same=10, fixed=44, other=49, none=3, added=162, scenes=293, title="値上げの回")
    html = client.get("/materials?channel=economy").text
    for text in ("採用193場面のうち98がそのまま", "採用140場面のうち12がそのまま", "採用103場面のうち10がそのまま",
                 "<b>51%</b>", "<b>9%</b>", "<b>10%</b>", "2026/12/25　287場面（最初の絵 282）", "改善後 まだありません"):
        assert html.count(text) >= 1, text
    rows = use_of()["before"]
    assert [(r["percent"], r["fixed"], r["other"], r["none"], r["counted"]) for r in rows] == [
        (51, 9, 86, 89, True), (9, 66, 62, 1, True), (10, 44, 49, 3, True)]
    assert use_of()["base"]["id"] == "20261225_073858_047dae"


def test_a_job_that_was_only_clicked_through_is_shown_but_not_compared(studio):  # noqa: F811
    client, _, root = studio
    quick = finished(root, "20270105_010000_aaaaaa", same=20, fixed=1, gap=2)
    lib = store.read(quick / "material_library.json")
    lib["history"].append({"at": "2026-12-28T00:00:00+00:00", "action": "select", "no": "1", "candidate_id": "1-a"})
    store.save(quick / "material_library.json", lib)  # 1つだけ、後の日に選び直した
    finished(root, "20270106_010000_bbbbbb", same=20, fixed=1, gap=30)  # 同じ結果でも、見比べながら選んだ回
    finished(root, "20270107_010000_cccccc", same=18, fixed=2, other=1, gap=2)  # 先に差し替えを済ませてから、まとめて採用した回
    found = use_of()
    assert {r["id"][:8]: r["counted"] for r in found["after"]} == {"20270105": False, "20270106": True, "20270107": True}
    assert (found["later"]["same"], found["later"]["chosen"], found["later"]["percent"]) == (38, 42, 90)
    assert "数秒おきに続けて採用した回なので、比べる数に入れていません" in client.get("/materials?channel=economy").text


def test_old_records_without_the_picked_picture_are_told_apart_too(studio):  # noqa: F811
    """2026年10月の採用の記録には、どの絵を採用したかが残っていない。採用の取り消しは、押した数に入れない。"""
    _, _, root = studio
    for job_id, gap in (("20261020_010000_aaaaaa", 1), ("20261021_010000_bbbbbb", 30)):
        folder = finished(root, job_id, same=20, gap=gap)
        lib = store.read(folder / "material_library.json")
        for entry in lib["history"]:
            entry.pop("candidate_id", None)
        store.save(folder / "material_library.json", lib)
    counted = {r["id"][:8]: r["counted"] for r in use_of()["before"]}
    assert counted["20261020"] is False and counted["20261021"] is True
    undone = [{"action": "select", "no": str(n), "candidate_id": None, "at": f"2026-10-20T00:00:{n:02}+00:00"} for n in range(9)]
    assert first_use._hurried({"history": undone}, {str(n): "x" for n in range(9)}) == 0


def test_new_jobs_are_compared_with_the_number_before_the_change(studio):  # noqa: F811
    client, _, root = studio
    assert use_of()["base"]["percent"] == 51 and use_of("russia")["base"]["percent"] == 31
    finished(root, "20261231_235959_aaaaaa", same=6, fixed=4)
    finished(root, "20270105_010000_aaaaaa", same=9, fixed=1)
    found = use_of()
    assert [len(found[k]) for k in ("after", "before")] == [1, 2]  # 比べる元の回が一覧に無くても、数えておいた数を出す
    assert found["later"]["percent"] is None and "改善後 まだ10場面だけ" in client.get("/materials?channel=economy").text
    finished(root, "20270106_010000_bbbbbb", same=6, fixed=4)
    assert use_of()["later"] == {"jobs": 2, "same": 15, "chosen": 20, "percent": 75}
    assert "改善後 <b>75%</b>" in client.get("/materials?channel=economy").text

    # ロシアの 31% は図解の回の数。場面ごとの素材の回は、見せるだけで比べない
    finished(root, "20270107_010000_cccccc", same=5, fixed=5, channel="roshia")
    finished(root, "20270108_010000_dddddd", same=18, fixed=2, channel="roshia", diagram_options={"x": 1}, diagram_title="第1章")
    found = use_of("russia")
    assert [(r["counted"], r["note"][:8]) for r in found["after"]] == [(True, ""), (False, "場面ごとの素材の")]
    assert found["later"]["percent"] == 90
    html = client.get("/materials?channel=russia").text
    assert "図解スタジオで作った29回" in html and "採用782枚のうち246がそのまま" in html and "第1章" in html


def test_small_trial_and_other_channel_jobs_are_left_out(studio):  # noqa: F811
    client, _, root = studio
    finished(root, "20270105_010000_aaaaaa", same=4)
    finished(root, "20270105_020000_bbbbbb", same=30, channel="otona")
    options = {"engine": appmod.channel_diagrams.ENGINE, "trial": True}
    finished(root, "20270105_030000_cccccc", same=30, channel="roshia", diagram_options=options)
    assert not use_of()["after"] and not use_of()["later"]["chosen"]
    assert not use_of("russia")["after"]  # 切り替える前の、試しの入口から作った回
    assert use_of("otona") is None and "そのまま使えた割合" not in client.get("/materials?channel=otona").text


def test_opening_the_list_again_reads_only_the_jobs_that_changed(studio, monkeypatch):  # noqa: F811
    client, _, root = studio
    d, _, first = make_job(root)
    choose(d, first)
    finished(root, "20261225_073858_047dae", same=6, other=4)
    counted, opened, count, read = [], [], first_use.count, store.read
    monkeypatch.setattr(first_use, "count", lambda rows, lib: (counted.append(len(rows)), count(rows, lib))[1])
    monkeypatch.setattr(store, "read", lambda path, *a: (opened.append(path.name), read(path, *a))[1])
    assert use_of()["base"]["percent"] == 60 and sorted(counted) == [3, 10]
    opened.clear()
    before = material_history.index(appmod, "economy")
    assert sorted(counted) == [3, 10] and "material_library.json" not in opened and "rows_progress.json" not in opened
    assert {j["id"]: j["selected"] for j in before["jobs"]} == {"sample": 1, "20261225_073858_047dae": 10}
    store.selection_change(d, {"revision": store.load_library(d)["revision"], "no": 1, "action": "clear"})
    after = material_history.index(appmod, "economy")
    assert sorted(counted) == [3, 10] and {j["id"]: j["selected"] for j in after["jobs"]}["sample"] == 0  # 採用の無い回は数えない
    choose(d, first)
    assert use_of()["base"]["percent"] == 60 and sorted(counted) == [3, 3, 10]  # 変わった回だけ


def test_a_broken_record_neither_closes_the_list_nor_is_remembered(studio, monkeypatch):  # noqa: F811
    client, _, root = studio
    finished(root, "20261225_073858_047dae", same=6, other=4)
    broken = finished(root, "20261226_010000_aaaaaa", same=8)
    lib = store.read(broken / "material_library.json")
    store.save(broken / "material_library.json", {**lib, "candidates": ["壊れた記録"]})
    assert use_of()["unread"] == 1 and [r["percent"] for r in use_of()["before"]] == [60]
    html = client.get("/materials?channel=economy").text
    assert "数えられなかった回が1つあります" in html and "20261226_010000_aaaaaaの回" in html
    store.save(broken / "material_library.json", lib)

    rows = store.source_rows  # 場面の記録だけが、その時だけ読めなかった
    monkeypatch.setattr(store, "source_rows", lambda folder: (_ for _ in ()).throw(OSError("busy")))
    assert use_of()["unread"] == 1
    monkeypatch.setattr(store, "source_rows", rows)
    assert not use_of()["unread"] and len(use_of()["before"]) == 2


def test_a_published_job_stays_in_the_table_after_its_pictures_are_removed(studio):  # noqa: F811
    client, _, root = studio
    d = finished(root, "20261225_073858_047dae", same=6, other=4, title="公開した回")
    finished(root, "20261227_010000_aaaaaa", same=6, other=4)
    marker = material_history.production_history.marker(d)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")
    history = material_history.index(appmod, "economy")
    assert [j["id"] for j in history["jobs"]] == ["20261227_010000_aaaaaa"] and not history["warning"]
    assert history["first_use"]["base"]["href"] == "/production-history/" + d.name
    html = client.get("/materials?channel=economy").text
    assert "公開した回" in html and f'data-job="{d.name}"' not in html


def test_the_table_is_hidden_in_the_list_of_one_project(studio):  # noqa: F811
    client, _, root = studio
    d, project, first = make_job(root)
    choose(d, first)
    finished(root, "20261225_073858_047dae", same=6, other=4)
    assert 'class="first-use"' in client.get("/materials?channel=economy").text
    assert 'class="first-use"' not in client.get("/materials?channel=economy&project=" + project["project_id"]).text


@pytest.mark.parametrize("same,chosen,shown", [(98, 193, 51), (246, 782, 31), (1, 200, 1), (1, 201, 0), (199, 200, 100), (5, 5, 100)])
def test_percent_rounds_half_up(same, chosen, shown):
    assert first_use.percent(same, chosen) == shown
