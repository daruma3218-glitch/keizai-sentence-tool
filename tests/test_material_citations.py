"""出典を場面へ結び付け、編集指示へ足す（2026-12-22 さゆみさん）。原稿スタジオ・外のページ・AI は偽物に差し替える。"""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deploy_guard
import material_citations as citations
import material_store as store
import trello_source
from test_edit_notes import HEADERS, appmod, sample  # noqa: F401  同じ見本の案件を使う

URL = "/api/material-jobs/sample"
PAPER = {"kind": "paper", "authors": [{"family": "Fuest", "given": "Clemens"}, {"family": "Neumeier", "given": "Florian"}], "year": "2025",
         "title": "The pass-through", "container": "International Tax and Public Finance", "volume": "32", "issue": "1", "pages": "51-97", "via": "doi"}


def test_formats_follow_the_request():
    assert citations.render(PAPER) == (
        "Fuest・Neumeier（2025、International Tax and Public Finance）",
        "Clemens Fuest・Florian Neumeier（2025）「The pass-through」International Tax and Public Finance、32巻1号、51-97ページ")
    japanese = {"kind": "paper", "authors": [{"family": "白石", "given": "浩介"}], "year": "2016", "title": "消費増税時の価格転嫁",
                "container": "財政研究", "volume": "12", "issue": "", "pages": "119-146"}
    assert citations.render(japanese) == ("白石（2016、財政研究）", "白石浩介（2016）「消費増税時の価格転嫁」財政研究、12巻、119-146ページ")
    official = {"kind": "official", "publisher": "総務省統計局", "year": "2026", "title": "「家計調査」の結果", "figure": "表22-1", "pages": ""}
    assert citations.render(official) == ("総務省統計局（2026）", "総務省統計局（2026）「『家計調査』の結果」表22-1")
    # 該当する情報がない項目は省く
    assert citations.render({"kind": "international", "publisher": "OECD", "year": "", "title": "Data"}) == ("OECD", "OECD「Data」")
    three = dict(PAPER, authors=[*PAPER["authors"], {"family": "Stöhlker", "given": "Daniel"}], pages="105416")
    assert citations.render(three)[0].startswith("Fuestほか（") and citations.render(three)[1].endswith("論文番号105416")


def test_values_absent_from_the_source_are_dropped_not_guessed():
    evidence = "国税庁 令和7年分 民間給与実態統計調査 令和8年9月公表"
    item, dropped = citations.checked({"kind": "official", "publisher": "国税庁", "year": "2026", "title": "令和7年分 民間給与実態統計調査",
                                       "figure": "図表9", "volume": "", "names": ["国税庁"]}, evidence)
    assert (item["publisher"], item["year"], item["title"]) == ("国税庁", "2026", "令和7年分 民間給与実態統計調査")
    assert item["figure"] == "" and dropped == ["図表番号"]
    item, dropped = citations.checked({"kind": "paper", "authors": [{"family": "架空"}], "year": "2019", "title": "存在しない論文"}, evidence)
    assert not item["authors"] and not item["year"] and not item["title"]
    assert citations.missing(item) == ["著者", "発表年", "論文名", "掲載誌"]


def test_doi_is_found_in_addresses():
    assert citations.find_doi("https://link.springer.com/article/10.1007/s10797-023-09824-7") == "10.1007/s10797-023-09824-7"
    assert citations.find_doi("https://www.aeaweb.org/articles?id=10.1257/pol.20170504") == "10.1257/pol.20170504"
    assert citations.find_doi("https://example.test/doi/10.1111/jofi.12345/full") == "10.1111/jofi.12345"
    assert citations.find_doi("https://www.nta.go.jp/a.htm") == ""


@pytest.mark.parametrize("url", ["http://127.0.0.1/x", "https://localhost/x", "https://user:pass@example.com/", "https://example.com:8443/", "file:///etc/passwd", "ftp://example.com/x"])
def test_private_and_odd_addresses_are_refused(url):
    with pytest.raises(ValueError):
        citations.fetch(url)


def rows(*sentences):
    return [{"no": i, "sentence": s} for i, s in enumerate(sentences, 1)]


def test_edited_sentences_still_find_their_paragraph():
    paragraphs = [{"text": "スーパーの値段の話をします。今日は消費税です。", "urls": []},
                  {"text": "ドイツでは2020年に付加価値税を下げて、食料品の税率を7%から5%にしました。値札の約7割が下がりました。", "urls": ["https://a.test/"]}]
    found = citations.near(rows("こんにちは、今日は別の話です。", "ドイツは2020年に付加価値税を下げて、食料品の税率を7%から5%にしたんですね。"), paragraphs)
    assert found == {"2": ["https://a.test/"]}


def test_only_known_sources_are_linked_and_failure_keeps_the_paragraphs():
    sources = {"s1": {"caption": "A（2025）", "description": "A（2025）「甲」", "title": "甲"}, "s2": {"caption": "A（2025）", "description": "A（2025）「甲」", "title": "甲"}}
    table = rows("研究によると下がりました。", "そうなんですね。")
    answers = [{"no": 1, "ids": ["s1", "s2", "s9"]}, {"no": 2, "ids": ["s1"]}, {"no": 77, "ids": ["s1"]}, {"no": 1, "ids": "s1"}]
    assert citations.link(table, sources, {}, ask=lambda prompt: answers) == {"1": ["s1"]}  # 同じ表記の s2・無い s9・頼んでいない文は使わない

    def broken(prompt):
        raise RuntimeError("busy")
    assert citations.link(table, sources, {"1": ["s1"]}, ask=broken) == {}


def test_a_run_of_scenes_with_one_source_recommends_one_scene():
    table = rows("値段は下がりました。", "フュースト氏らの研究です。", "約7割でした。", "ところで。", "さて。", "税率の話です。", "国税庁の統計です。")
    groups = citations.plan(table, {"1": ["s1"], "2": ["s1"], "3": ["s1", "s2"], "6": ["s1"], "7": ["s3"]}, {"s3": {"publisher": "国税庁"}})
    assert [(g["nos"], g["pick"], g["ids"], g["named"]) for g in groups] == [
        (["1", "2", "3"], "2", ["s1"], True), (["6"], "6", ["s1"], False), (["7"], "7", ["s3"], True)]


def test_the_presenters_own_view_is_not_selected_as_the_source_view():
    table = rows("個人的な見立てですが、内閣府の分析を踏まえると、給付が向いています。", "内閣府の分析では、約1割でした。", "私はこう考えます。")
    sources = {"s1": {"publisher": "内閣府"}}
    assert [(g["pick"], g["named"]) for g in citations.plan(table, {"1": ["s1"], "2": ["s1"]}, sources)] == [("2", True)]
    assert [(g["pick"], g["named"]) for g in citations.plan(table, {"1": ["s1"]}, sources)] == [("1", False)]


@pytest.fixture
def ready(sample):
    d, client, first, second, third = sample
    source = {"url": "https://doi.org/10.1/x", "check": [], "ready": True, "caption": "Fuest（2025、ITPF）", "description": "Clemens Fuest（2025）「P」ITPF"}
    store.save(d / citations.FILE, {"version": 1, "status": "ready", "sources": {"s1": source, "s2": dict(source, caption="国税庁（2026）", description="国税庁（2026）「調査」"),
                                                                                "s3": dict(source, caption="", description="", ready=False)},
                                    "suggested": {"1": ["s1"]}, "related": {}})
    return client, d, first, second, third


BLOCK = "出典：Fuest（2025、ITPF）\n概要欄：Clemens Fuest（2025）「P」ITPF"
OFFICE = "出典：国税庁（2026）\n概要欄：国税庁（2026）「調査」"


def insert(client, *items):
    return client.post(URL + "/citations/insert", json={"items": list(items)}, headers=HEADERS)


def ident(candidate):
    return candidate["id"] if isinstance(candidate, dict) else candidate


def test_insert_appends_without_overwriting_or_repeating(ready):
    client, d, first, *_ = ready
    client.post(URL + "/edit-note", json={"no": 1, "candidate_id": ident(first), "note": "ゆっくり拡大"}, headers=HEADERS)
    result = insert(client, {"no": 1, "ids": ["s1", "s2"]}).get_json()
    assert result["inserted"] == 1 and result["library"]["edit_notes"][ident(first)] == f"ゆっくり拡大\n{BLOCK}\n{OFFICE}"
    again = insert(client, {"no": 1, "ids": ["s1"]}).get_json()
    assert again["inserted"] == 0 and again["library"]["edit_notes"][ident(first)] == f"ゆっくり拡大\n{BLOCK}\n{OFFICE}"
    # 画像を採用していない場面は、その場面の欄へ
    assert insert(client, {"no": 2, "ids": ["s2"]}).get_json()["library"]["scene_edit_notes"]["2"] == OFFICE


def test_insert_rejects_unknown_or_unfinished_sources_and_long_notes(ready):
    client, d, first, *_ = ready
    for item in ({"no": 1, "ids": ["s9"]}, {"no": 99, "ids": ["s1"]}, {"no": 1, "ids": []}, {"no": 1, "ids": ["s3"]}):
        assert insert(client, item).status_code == 409
    client.post(URL + "/edit-note", json={"no": 1, "candidate_id": ident(first), "note": "長" * 1990}, headers=HEADERS)
    result = insert(client, {"no": 1, "ids": ["s1"]}, {"no": 2, "ids": ["s1"]}).get_json()
    assert result["full"] == ["1"] and result["inserted"] == 1 and result["library"]["edit_notes"][ident(first)] == "長" * 1990


def choose(client, action, no=1, candidate=None):
    lib = client.get(URL).get_json()["library"]
    response = client.post(URL + "/selection", headers=HEADERS, json={"revision": lib["revision"], "selection_revision": lib["selection_revision"],
                                                                      "no": no, "action": action, "candidate_id": candidate})
    assert response.status_code == 200, response.get_json()
    return response.get_json()["library"]


def test_citations_follow_the_scene_when_the_chosen_image_changes(ready):
    client, d, first, second, _ = ready
    client.post(URL + "/edit-note", json={"no": 1, "candidate_id": ident(first), "note": "この画像だけの指示"}, headers=HEADERS)
    insert(client, {"no": 1, "ids": ["s1"]})
    lib = choose(client, "select", candidate=ident(second))
    assert lib["edit_notes"] == {ident(first): "この画像だけの指示", ident(second): BLOCK}  # 画像の指示は画像に、出典は場面に付く
    lib = choose(client, "clear", candidate=ident(second))
    assert lib["scene_edit_notes"]["1"] == BLOCK and ident(second) not in lib["edit_notes"]
    lib = choose(client, "undo")
    assert lib["edit_notes"][ident(second)] == BLOCK and "1" not in lib["scene_edit_notes"]
    # 人が消した出典は、次の差し替えで戻ってこない
    client.post(URL + "/edit-note", json={"no": 1, "candidate_id": ident(second), "note": ""}, headers=HEADERS)
    assert BLOCK not in json.dumps(choose(client, "select", candidate=ident(first)), ensure_ascii=False)


def test_edited_source_is_used_afterwards_and_survives_a_reload(ready):
    client, d, *_ = ready
    view = client.post(URL + "/citations/edit", json={"id": "s3", "caption": "出典：国会会議録（2026）", "description": "概要欄：参議院（2026）\n「会議録」"}, headers=HEADERS).get_json()
    assert view["sources"]["s3"]["caption"] == "国会会議録（2026）" and view["sources"]["s3"]["ready"]
    assert insert(client, {"no": 2, "ids": ["s3"]}).get_json()["library"]["scene_edit_notes"]["2"] == "出典：国会会議録（2026）\n概要欄：参議院（2026） 「会議録」"
    assert client.post(URL + "/citations/edit", json={"id": "s3", "caption": "", "description": "x"}, headers=HEADERS).status_code == 409


WORKER = {"found": True, "title": "回の題", "url": "https://genkou.apprendre.jp/p/x", "memo": [{"url": "https://www.nta.go.jp/a.htm", "line": "国税庁「民間給与実態統計調査」2026年"}],
          "paragraphs": [{"text": "値段は同じでも中身が減ります。", "urls": ["https://www.nta.go.jp/a.htm", "https://doi.org/10.1234/x"]}]}


def prepare(d, worker=WORKER, ask=None):
    def answer(prompt):
        if "次の資料それぞれ" in prompt:
            return [{"id": "s1", "kind": "official", "publisher": "国税庁", "year": "2026", "title": "民間給与実態統計調査"}]
        return [{"no": 1, "ids": ["s2"]}]
    with patch.object(citations, "crossref", lambda doi, **k: dict(PAPER)), \
         patch.object(citations, "read_source", side_effect=OSError("offline")), patch.object(citations, "_ask", ask or answer):
        citations.prepare(d, lambda sentences: worker)
    return citations.public(d)


def test_prepare_reads_describes_and_links(sample):
    d, *_ = sample
    view = prepare(d)
    assert view["status"] == "ready" and view["suggested"] == {"1": ["s2"]} and view["related"] == {"1": ["s1", "s2"]}
    assert view["sources"]["s1"]["description"] == "国税庁（2026）「民間給与実態統計調査」"
    assert view["sources"]["s1"]["check"] == ["ページを読めなかったので、調査メモから作りました"] and view["sources"]["s2"]["ready"]
    citations.edit(d, "s1", "直した表記", "直した概要欄")
    assert prepare(d)["sources"]["s1"]["caption"] == "直した表記"  # 読み込み直しても、人の直しを残す
    # AI が使えない時も、段落の出典から選べる
    d2 = prepare(d, ask=lambda prompt: (_ for _ in ()).throw(RuntimeError("busy")))
    assert d2["status"] == "ready" and d2["related"]["1"] == ["s1", "s2"]


def test_missing_project_or_urls_is_reported_plainly(sample):
    d, *_ = sample
    assert "見つかりませんでした" in prepare(d, {"found": False})["message"]
    view = prepare(d, dict(WORKER, paragraphs=[{"text": "文", "urls": []}]))
    assert view["status"] == "empty" and "登録されていません" in view["message"]


def test_interrupted_preparation_can_be_restarted_and_deploy_waits(sample, monkeypatch):
    d, client, *_ = sample
    store.save(d / citations.FILE, {"version": 1, "status": "running", "sources": {}, "suggested": {}, "related": {}})
    assert citations.public(d)["status"] == "failed"
    monkeypatch.setattr(citations, "_ACTIVE", {"sample"})
    assert citations.public(d)["status"] == "running" and citations.running_count() == 1
    assert deploy_guard.jobs_busy_for(appmod)


def test_only_studio_channels_ask_the_worker(sample):
    d, client, *_ = sample
    assert client.get(URL + "/citations").get_json()["supported"] is False  # 見本の案件は旧い番号のチャンネル
    assert client.post(URL + "/citations", json={}, headers=HEADERS).status_code == 409
    with patch.object(trello_source, "_request", return_value={"found": False}) as ask:
        trello_source.citations("economy", "member@example.test", "https://trello.com/c/Ab3dE6gH", ["文"] * 200)
    assert ask.call_args.args == ("keizai", "member@example.test")
    assert ask.call_args.kwargs["operation"] == "citations" and ask.call_args.kwargs["source_id"] == "trello:Ab3dE6gH" and len(ask.call_args.kwargs["sample"]) == 40
    for channel, email in (("otona", "member@example.test"), ("economy", "")):
        with pytest.raises(trello_source.SourceError):
            trello_source.citations(channel, email, "", ["文"])


def test_writing_requires_the_page_token(ready):
    client, *_ = ready
    for path in ("/citations", "/citations/add", "/citations/edit", "/citations/insert"):
        assert client.post(URL + path, json={}).status_code in (400, 403), path
