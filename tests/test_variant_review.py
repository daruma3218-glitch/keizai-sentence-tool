"""手直し・追加の候補の自動の見直し（2026-12-22 社長「自分で見直しして、何度もスタッフが生成する手間を省く」）。

判定役も画像生成も偽物で動かす（外へは出ない）。
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deploy_guard  # noqa: E402
import material_autoreview as auto  # noqa: E402
import material_routes  # noqa: E402
import material_store as store  # noqa: E402
import subscription_runtime  # noqa: E402
import variant_review as vr  # noqa: E402
from test_materials import choose, make_job, studio  # noqa: E402,F401

SCRIPT = "フランスが2009年に、店内飲食の税率を19.6%から5.5%へ引き下げたときのことです。"
GOOD = {"texts": ["19.6%", "5.5%"], "text_errors": [], "requests": [{"task": "背景を薄く", "done": "yes"}],
        "unrequested": [], "fix": ""}


def judge(**changes):
    return {**GOOD, **changes}


def error(seen, correct, certain=True):
    return {"seen": seen, "correct": correct, "why": "原稿と違う", "certain": certain}


# ---- 合否の決め方 ----

def test_only_what_is_certainly_wrong_fails():
    result = vr.verdict(judge(), script=SCRIPT, edited=True)
    assert result["ok"] is True and result["problems"] == [] and result["fix"] == ""
    unsure = vr.verdict(judge(text_errors=[error("5.5%", "5.6%", certain=False)]), script=SCRIPT, edited=True)
    assert unsure["ok"] is True
    small = vr.verdict(judge(unrequested=[{"what": "線が少し細い", "serious": False}]), script=SCRIPT, edited=True)
    assert small["ok"] is True
    hidden = vr.verdict(judge(requests=[{"task": "場面181の絵を入れる", "done": "unknown"}]), script=SCRIPT, edited=True)
    assert hidden["ok"] is True  # 画像だけでは確かめられない依頼では落とさない


def test_wrong_text_unfinished_request_and_lost_parts_fail():
    result = vr.verdict(judge(text_errors=[error("給与額", "給付額")], fix="「給与額」を「給付額」に",
                              unrequested=[{"what": "「給付額」が「給与額」に変わった", "serious": True}]),
                        script="給付額の1割", edited=True)
    assert result["problems"] == ["文字「給与額」は「給付額」のはず"]  # 同じ変化を2度書かない
    assert result["from_source"] is False and result["wrong_text"] == ["給与額"]
    result = vr.verdict(judge(requests=[{"task": "矢印をすべて消す", "done": "partly", "missing": "右の矢印が残る"}],
                              unrequested=[{"what": "左の人物が消えた", "serious": True}], fix="矢印を消す"),
                        script=SCRIPT, edited=True)
    assert result["ok"] is False and result["from_source"] is True and result["wrong_text"] == []
    assert result["problems"] == ["依頼「矢印をすべて消す」が一部だけ（右の矢印が残る）", "頼んでいない変化：左の人物が消えた"]


def test_code_catches_a_clipped_number_the_judge_only_transcribed():
    assert vr.clipped_numbers(["9.6%→5.5%"], SCRIPT) == [("9.6%", "19.6%")]
    assert vr.clipped_numbers(["平均 4,659円"], "4万4,659円のすべて") == [("4659円", "4万4659円")]
    assert vr.clipped_numbers(["９．６％"], SCRIPT) == [("9.6%", "19.6%")]
    # 依頼された数字・正しい数字も画像に有る時・1桁の数・年数は数えない
    assert vr.clipped_numbers(["9.6%"], SCRIPT, "9.6%にして") == []
    assert vr.clipped_numbers(["19.6%", "9.6%"], SCRIPT) == []
    assert vr.clipped_numbers(["1%"], "約21%でした") == []
    assert vr.clipped_numbers(["20年"], "2020年に下げた") == []
    result = vr.verdict(judge(texts=["9.6%", "5.5%"]), script=SCRIPT, edited=True)
    assert result["problems"] == ["数字「9.6%」は原稿では「19.6%」"] and "「19.6%」に直す" in result["fix"]


def test_a_year_that_never_appears_in_the_manuscript_is_reported():
    manuscript = "2027年4月に減税が始まります。\n2027年4月1日から。\n2029年4月に8%へ戻ります。"
    assert vr.wrong_dates(["2026年4月", "1%"], manuscript) == [("2026年4月", "2027年4月", False)]
    assert vr.wrong_dates(["2027年4月"], manuscript) == [] == vr.wrong_dates(["2026年5月"], manuscript)
    assert vr.wrong_dates(["2026年4月"], manuscript, "2026年4月と入れて") == []
    result = vr.verdict(judge(texts=["2026年4月"]), script="", manuscript=manuscript, edited=True)
    assert result["problems"] == ["「2026年4月」は原稿に出てこない（原稿は「2027年4月」など）"]
    assert result["fix"] == ""  # 直す先が決まらない時は、描き直しの指示を作らない
    single = vr.verdict(judge(texts=["2026年4月"]), script="", manuscript="2027年4月に始まる", edited=True)
    assert "「2027年4月」に直す" in single["fix"]


def test_review_sends_both_images_and_never_guesses(tmp_path):
    for name in ("before", "after"):
        Image.new("RGB", (64, 36), "white").save(tmp_path / f"{name}.png")
    seen = []

    def generate(system, query, **kw):
        seen.append((query, kw))
        return "```json\n" + json.dumps(judge(), ensure_ascii=False) + "\n```", {}
    args = dict(sentence=SCRIPT, before="前", after="後", instruction="背景を薄く {波かっこも}", generate=generate)
    assert vr.review(tmp_path / "after.png", source_path=tmp_path / "before.png", **args)["ok"] is True
    assert vr.review(tmp_path / "after.png", **args)["ok"] is True
    assert [len(kw["attachments"]) for _, kw in seen] == [2, 1]
    assert "直す前の画像" in seen[0][0] and "新しく描いた候補" in seen[1][0]
    assert all(SCRIPT in q and "{波かっこも}" in q and kw["notify"] is False for q, kw in seen)
    for broken in ("読めない答え", '{"ok": true}', "[]"):
        result = vr.review(tmp_path / "after.png", **{**args, "generate": lambda *a, **k: (broken, {})})
        assert result["ok"] is None and result["problems"] == []


# ---- 素材画面での流れ ----

class Inline:
    def submit(self, function, *args):
        function(*args)


@pytest.fixture
def reviewed(studio, monkeypatch):
    """偽の判定役（答えを順に返す）と偽の画像生成で、手直しを1回送る道具。"""
    client, headers, root = studio
    d, _, original = make_job(root)
    monkeypatch.setenv("MATERIAL_AUTO_REVIEW", "on")
    monkeypatch.setenv("KEIZAI_OPENAI_API_KEY", "offline-key")
    monkeypatch.setattr(auto, "_POOL", Inline())
    answers, asked, drawn = [], [], []

    def generate(system, query, **kw):
        asked.append((query, kw))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer, ensure_ascii=False), {}

    def draw(**kw):
        drawn.append(kw)
        if len(drawn) in draw.fail:
            return [{"success": False, "error": "x"}]
        Image.new("RGB", (32, 18), (len(drawn) * 20, 90, 60)).save(kw["output_dir"] / "new.png")
        return [{"success": True, "filename": "new.png"}]
    draw.fail = ()
    monkeypatch.setattr(subscription_runtime, "generate", generate)
    monkeypatch.setattr("generator.run_parallel_generation", draw)

    def edit(request_id, source=original, **body):
        lib = store.load_library(d)
        response = client.post("/api/material-jobs/sample/variant", headers=headers, data={
            "request_id": request_id, "no": "1", "kind": "edit", "candidate_id": source["id"],
            "instruction": "矢印を赤にして", "count": "1", "revision": str(lib["revision"]), **body})
        assert response.status_code == 200, response.text
        return client.get("/api/material-jobs/sample/reviews").get_json()
    return SimpleNamespace(client=client, headers=headers, d=d, original=original, answers=answers, asked=asked,
                           drawn=drawn, draw=draw, edit=edit, monkeypatch=monkeypatch, lib=lambda: store.load_library(d))


def test_a_good_edit_is_marked_reviewed_without_another_image(reviewed):
    choose(reviewed.d, reviewed.original)
    reviewed.answers += [judge()]
    state = reviewed.edit("edit-good-0001")
    candidate = reviewed.lib()["candidates"]["1"][-1]
    assert state["reviews"] == {candidate["id"]: {"no": "1", "status": "ok", "problems": []}}
    assert state["active"] is False and auto.running_count() == 0
    assert len(reviewed.drawn) == 1
    query, kw = reviewed.asked[0]
    assert "価格と供給の関係を見ます。" in query and "次の文: 前の図を見ながら続けます。" in query and "矢印を赤にして" in query
    assert kw["channel"] == "keizai" and kw["job_id"] == "sample"
    assert "review" not in str(store.handoff(reviewed.d)["rows"][0]["asset"])  # 候補の記録には書き足さない


def test_a_wrong_edit_is_redrawn_once_and_reviewed_again(reviewed):
    choose(reviewed.d, reviewed.original)
    before = store.selection_hash(reviewed.d)
    reviewed.answers += [judge(text_errors=[error("9.6%", "19.6%")], fix="「9.6%」を「19.6%」に"), judge()]
    state = reviewed.edit("edit-wrong-001")
    first, second = reviewed.lib()["candidates"]["1"][-2:]
    assert second["label"] == "自動で直した案" and second["parent_id"] == first["id"] and second["route"] == "diagram"
    assert state["reviews"][first["id"]] == {"no": "1", "status": "ng", "redraw_id": second["id"],
                                             "problems": ["文字「9.6%」は「19.6%」のはず"]}
    assert state["reviews"][second["id"]] == {"no": "1", "status": "ok", "problems": [], "redraw_of": first["id"]}
    redraw = reviewed.drawn[1]
    assert redraw["edit_image_path"] == str((reviewed.d / first["filename"]).resolve())  # できた絵のその文字だけ
    assert redraw["prompts"][0]["edit_instruction"] == "「9.6%」を「19.6%」に"
    assert redraw["prompts"][0]["edit_mode"] == "instruction_only" and redraw["style_lock_text"] == "same flat drawing"
    lib = reviewed.lib()
    assert lib["selections"]["1"] == reviewed.original["id"] and store.selection_hash(reviewed.d) == before
    fixes = [op for op in lib["requests"].values() if op["kind"] == "auto_fix"]
    assert len(fixes) == 1 and fixes[0]["requested_images"] == 1 and fixes[0]["status"] == "completed"
    assert not list(reviewed.d.glob(".variant-*"))


def test_it_never_redraws_twice(reviewed):
    wrong = judge(requests=[{"task": "矢印を赤く", "done": "no", "missing": "黒いまま"}], fix="矢印を赤く")
    reviewed.answers += [wrong, wrong]
    state = reviewed.edit("edit-twice-001")
    assert len(reviewed.drawn) == 2 and len(reviewed.asked) == 2
    last = reviewed.lib()["candidates"]["1"][-1]
    assert state["reviews"][last["id"]]["status"] == "ng"
    assert state["reviews"][last["id"]]["problems"] == ["依頼「矢印を赤く」が入っていない（黒いまま）"]


def test_both_of_two_requested_candidates_can_be_fixed(reviewed):
    wrong = judge(text_errors=[error("9.6%", "19.6%")], fix="直す")
    reviewed.answers += [wrong, judge(), wrong, judge()]
    number = iter(range(1, 10))

    def draw(**kw):
        reviewed.drawn.append(kw)
        out = []
        for _ in kw["prompts"]:
            n = next(number)
            Image.new("RGB", (32, 18), (n * 20, 90, 60)).save(kw["output_dir"] / f"{n}.png")
            out.append({"success": True, "filename": f"{n}.png"})
        return out
    reviewed.monkeypatch.setattr("generator.run_parallel_generation", draw)
    state = reviewed.edit("edit-pair-0001", count="2")
    assert sorted(r["status"] for r in state["reviews"].values()) == ["ng", "ng", "ok", "ok"]
    assert len(reviewed.drawn) == 3


def test_an_unrequested_change_starts_again_from_the_image_before_the_edit(reviewed):
    reviewed.answers += [judge(unrequested=[{"what": "左の人物が消えた", "serious": True}], fix="人物を戻す"), judge()]
    reviewed.edit("edit-lost-0001")
    redraw = reviewed.drawn[1]
    assert redraw["edit_image_path"] == str((reviewed.d / reviewed.original["filename"]).resolve())
    asked = redraw["prompts"][0]["edit_instruction"]
    assert asked.startswith("矢印を赤にして") and "左の人物が消えた" in asked


@pytest.mark.parametrize("why", ["judge_failed", "no_fix", "flag_mode", "scene_busy", "hidden", "full"])
def test_when_it_must_not_draw_again(reviewed, monkeypatch, why):
    wrong = judge(text_errors=[error("9.6%", "19.6%")], fix="" if why == "no_fix" else "直す")
    reviewed.answers += [RuntimeError("worker down") if why == "judge_failed" else wrong]
    real = vr.review

    def during(path, **kw):  # 見直しの間に、スタッフが先へ進んだ
        candidate = reviewed.lib()["candidates"]["1"][-1]
        if why == "scene_busy":
            material_routes.ACTIVE[("sample", "1")] = "another-request"
        if why == "hidden":
            lib = reviewed.lib()
            lib["hidden_candidates"][candidate["id"]] = True
            store.commit_library(reviewed.d, lib, "hide")
        if why == "full":
            monkeypatch.setattr(store, "storage_status", lambda root: {"level": "full", "message": ""})
        return real(path, **kw)
    monkeypatch.setattr(vr, "review", during)
    if why == "flag_mode":
        monkeypatch.setenv("MATERIAL_AUTO_REVIEW", "flag")
    state = reviewed.edit("edit-stop-0001")
    material_routes.ACTIVE.clear()
    assert len(reviewed.drawn) == 1  # 頼まれた1枚だけ
    [review] = state["reviews"].values()
    assert review["status"] == ("unknown" if why == "judge_failed" else "ng")


def test_the_same_text_is_not_redrawn_again_when_staff_kept_the_first_image(reviewed):
    wrong = judge(text_errors=[error("今の税率", "税込価格")], fix="見出しを直す")
    reviewed.answers += [wrong, judge(), wrong]
    reviewed.edit("edit-keep-0001")
    kept = reviewed.lib()["candidates"]["1"][-2]  # 自動で直した案でなく、元の候補から続けた
    state = reviewed.edit("edit-keep-0002", source=kept)
    assert len(reviewed.drawn) == 3  # 手直し2回＋自動1回
    last = reviewed.lib()["candidates"]["1"][-1]
    assert state["reviews"][last["id"]]["status"] == "ng" and "redraw_id" not in state["reviews"][last["id"]]


def test_a_failed_redraw_keeps_the_finding_and_the_candidate(reviewed):
    reviewed.draw.fail = (2,)
    reviewed.answers += [judge(text_errors=[error("9.6%", "19.6%")], fix="直す")]
    state = reviewed.edit("edit-fail-0001")
    lib = reviewed.lib()
    assert len(lib["candidates"]["1"]) == 2
    assert [op["status"] for op in lib["requests"].values() if op["kind"] == "auto_fix"] == ["failed"]
    [review] = state["reviews"].values()
    assert review["status"] == "ng" and review["problems"] and auto.running_count() == 0


@pytest.mark.parametrize("how", ["photo", "combine"])
def test_photo_edits_and_combinations_are_only_flagged(reviewed, how):
    lib = reviewed.lib()
    Image.new("RGB", (64, 36), "orange").save(reviewed.d / "photo.png")
    photo = store.snapshot(reviewed.d, lib, "2", reviewed.d / "photo.png", "取り込み", {"origin": "upload", "route": "realphoto"})
    own = store.snapshot(reviewed.d, lib, "1", reviewed.d / "photo.png", "取り込み", {"origin": "upload", "route": "realphoto"})
    store.commit_library(reviewed.d, lib, "upload")
    reviewed.answers += [judge(text_errors=[error("9.6%", "19.6%")], fix="直す")]
    extra = {"source": own} if how == "photo" else {"combine_no": "2", "combine_id": photo["id"]}
    state = reviewed.edit("edit-photo-001", **extra)
    assert len(reviewed.drawn) == 1  # 描き直すと、指定の外の写真まで変わりうる
    assert [r["status"] for r in state["reviews"].values()] == ["ng"]


def test_images_that_are_not_drawn_by_ai_are_not_reviewed(reviewed):
    assert reviewed.edit("flip-0000001", kind="flip")["reviews"] == {}
    assert reviewed.asked == []


def test_deployment_waits_for_reviews_and_a_restart_leaves_no_spinner(reviewed, monkeypatch):
    module = SimpleNamespace(_jobs_lock=__import__("threading").Lock(), _jobs={}, OUTPUT_DIR=reviewed.d / "none")
    module.OUTPUT_DIR.mkdir()
    seen = []
    reviewed.answers += [judge()]
    real = vr.review
    monkeypatch.setattr(vr, "review", lambda *a, **k: (seen.append(
        (deploy_guard.jobs_busy_for(module), auto.public(reviewed.d))), real(*a, **k))[1])
    reviewed.edit("edit-guard-001")
    busy, during = seen[0]
    assert busy is True and during["active"] is True
    assert [r["status"] for r in during["reviews"].values()] == ["checking"]
    assert deploy_guard.jobs_busy_for(module) is False
    # 途中で再起動した記録（このプロセスでは動いていない）
    auto._save(reviewed.d, "1-abc", no="1", status="checking", problems=[])
    auto._save(reviewed.d, "1-def", no="1", status="redrawing", problems=["文字が違う"])
    state = auto.public(reviewed.d)
    assert state["active"] is False
    assert (state["reviews"]["1-abc"]["status"], state["reviews"]["1-def"]["status"]) == ("unknown", "ng")


def test_reviews_need_a_login(reviewed):
    with reviewed.client.session_transaction() as session:
        session.clear()
    assert reviewed.client.get("/api/material-jobs/sample/reviews").status_code == 401
