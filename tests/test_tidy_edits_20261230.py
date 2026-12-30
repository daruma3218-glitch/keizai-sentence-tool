"""手直しの指示のくみ取り（edit_brief）・見た目の見直し（layout_check）・種類を変えた作り直しの設計（2026-12-30 カラクリ）。

判定役も、指示を書く AI も、画像生成も偽物で動かす（外へは出ない）。
"""
import json
import time

import pytest
from PIL import Image

import edit_brief
import generator
import layout_check
import material_autoreview
import material_routes
import material_store as store
import pipeline as plmod
import prompter
import subscription_runtime
import variant_review as vr
import verifier
from test_scene_plan import WORLD
from test_scene_plan_redo import ai_answers, another, job, scene, sent, studio  # noqa: F401
from test_style_check import _setup_flag_check

BRIEF = "Remove the small sun icon at the top left. Center the remaining price card and keep 「税率」 unchanged."
OFF = {"kind": "off_center", "what": "下の枠の文字が左寄り", "serious": False}


def looks(*rows, fix="下の枠の文字を枠の中央に置く"):
    return {"layout": list(rows), "layout_fix": fix}


# ---- 指示を書く AI ----

def test_only_the_professor_world_uses_the_brief_and_both_can_be_switched_off(monkeypatch):
    assert edit_brief.wanted(WORLD) and layout_check.wanted(WORLD, "illustration")
    assert not edit_brief.wanted("same flat drawing") and not layout_check.wanted("", "diagram")
    assert not layout_check.wanted(WORLD, "realphoto") and not layout_check.wanted(WORLD, "map")
    monkeypatch.setenv("EDIT_BRIEF", "off")
    monkeypatch.setenv("LAYOUT_CHECK", "off")
    assert not edit_brief.wanted(WORLD) and not layout_check.wanted(WORLD)


def test_other_scenes_named_in_the_request():
    assert edit_brief.scenes_named("場面173の封筒と、№１８１ の人を足して", no=174) == ["173", "181"]
    assert edit_brief.scenes_named("場面174をもっと明るく", no=174) == [] == edit_brief.scenes_named("2027年にして")
    assert len(edit_brief.scenes_named("場面1と場面2と場面3")) == edit_brief.OTHER_SCENES


def test_the_brief_is_written_from_the_picture_and_never_stops_the_edit(tmp_path):
    for name in ("now", "other"):
        Image.new("RGB", (64, 36), "white").save(tmp_path / f"{name}.png")
    asked = []

    def generate(system, query, **kw):
        asked.append((query, kw))
        return f"```text\n{BRIEF}\n```", {}
    args = dict(sentence="{税率}が下がる。", before="前の文", others=[("173", tmp_path / "other.png")])
    assert edit_brief.write(tmp_path / "now.png", "太陽を消して", generate=generate, **args) == BRIEF
    query, kw = asked[0]
    assert "太陽を消して" in query and "{税率}が下がる。" in query and "2枚目は、依頼に出てくる場面173の絵" in query
    assert len(kw["attachments"]) == 2 and kw["notify"] is False and kw["model"] == edit_brief.MODEL[0]
    kw["cancel_check"]()  # 間に合っている間は止めない
    for answer in ("", "申し訳ありません。この絵は直せません。", "OK"):
        assert edit_brief.write(tmp_path / "now.png", "太陽を消して", generate=lambda *a, **k: (answer, {})) == ""

    def down(*a, **k):
        raise subscription_runtime.SubscriptionUnavailable("worker_unavailable")
    assert edit_brief.write(tmp_path / "now.png", "太陽を消して", generate=down) == ""
    assert edit_brief.write(tmp_path / "missing.png", "太陽を消して", generate=generate) == ""


def test_staff_do_not_wait_for_a_slow_answer(tmp_path, monkeypatch):
    Image.new("RGB", (64, 36), "white").save(tmp_path / "now.png")
    monkeypatch.setattr(edit_brief, "PATIENCE", 0.2)
    stopped = []

    def slow(*a, cancel_check, **k):
        try:
            for _ in range(100):
                time.sleep(0.05)
                cancel_check()
        except TimeoutError:
            stopped.append(True)
            raise
    began = time.monotonic()
    assert edit_brief.write(tmp_path / "now.png", "太陽を消して", generate=slow) == ""
    assert time.monotonic() - began < 2
    for _ in range(40):
        if stopped:
            break
        time.sleep(0.05)
    assert stopped  # 待つのをやめた後は、頼み続けない


def test_the_picture_model_gets_the_request_and_the_brief():
    plain = generator.instruction_edit_prompt("太陽を消して")
    assert "do not tidy up, rearrange or restyle" in plain and generator.instruction_edit_prompt("太陽を消して", "  ") == plain
    text = generator.instruction_edit_prompt("太陽を消して", BRIEF)
    assert "太陽を消して" in text and BRIEF in text and "rearrange" not in text
    assert "stays exactly the same" in text and "Do not add new text" in text and "follow the request" in text


# ---- 素材選びの手直し ----

@pytest.fixture
def brief(monkeypatch):
    calls = []

    def write(picture, instruction, **kw):
        calls.append({"picture": picture, "instruction": instruction, **kw})
        return brief.answer
    brief.answer = BRIEF
    monkeypatch.setattr(edit_brief, "write", write)
    return calls


def edit(client, d, sent, **data):
    lib = store.load_library(d)
    return another(client, d, sent, kind="edit", candidate_id=lib["candidates"]["1"][-1]["id"],
                   **{"instruction": "左上の太陽を消して", **data})


def test_a_whole_image_edit_passes_the_brief_to_the_picture_model(studio, sent, brief):
    client, root = studio
    d = job(root, scene())
    made = edit(client, d, sent)
    assert BRIEF in made["full"] and "左上の太陽を消して" in made["full"] and "ACCENT MARKS" in made["full"]
    [asked] = brief
    assert asked["instruction"] == "左上の太陽を消して" and asked["sentence"].startswith("税率が1%") and asked["others"] == []
    lib = store.load_library(d)
    note = lib["production_instructions"]["again"]
    assert note["input"] == "左上の太陽を消して" and note["prompts"] == [BRIEF]  # 打った文と、実際の指示の両方が残る


def test_without_a_brief_the_request_goes_as_typed(studio, sent, brief, monkeypatch):
    client, root = studio
    monkeypatch.setattr(edit_brief, "write", lambda *a, **k: "")
    made = edit(client, job(root, scene()), sent)
    assert generator.instruction_edit_prompt("左上の太陽を消して") in made["full"] and "edit_brief" not in made["entry"]


def test_marked_areas_presets_and_other_channels_are_asked_as_before(studio, sent, brief):
    client, root = studio
    d = job(root, scene())
    edit(client, d, sent, request_id="area", edit_scope="regions",
         regions=json.dumps([[[100, 100], [400, 100], [400, 400], [100, 400]]]))
    edit(client, d, sent, request_id="preset", preset="remove_text")
    context = store.read(d / "material_context.json")
    context["profile"]["worldview_desc"] = "same flat drawing"
    context.pop("generation_settings", None)
    store.save(d / "material_context.json", context)
    edit(client, d, sent, request_id="plain")
    assert brief == []


def test_the_picture_of_a_scene_named_in_the_request_is_shown_to_the_writer(studio, sent, brief):
    client, root = studio
    d = job(root, scene())
    rows = store.read(d / "rows_progress.json")["rows"]
    store.save(d / "rows_progress.json", {"rows": rows + [{**scene(), "no": 7, "sentence": "封筒です。", "filename": "7.png"}]})
    Image.new("RGB", (1536, 864), "red").save(d / "images" / "7.png")
    lib = store.load_library(d)
    store.sync_originals(d, lib)
    store.commit_library(d, lib, "sync")
    edit(client, d, sent, instruction="場面7の封筒を右下に足して。場面99は無視")
    [(no, picture)] = brief[0]["others"]
    assert no == "7" and picture.name == store.load_library(d)["candidates"]["7"][0]["filename"].split("/")[-1]


def test_the_automatic_fix_also_uses_the_brief_and_stops_when_staff_moved_on(studio, sent, brief, monkeypatch):
    client, root = studio
    d = job(root, scene())
    monkeypatch.setenv("MATERIAL_AUTO_REVIEW", "on")
    monkeypatch.setattr(material_autoreview, "_POOL", type("Now", (), {"submit": staticmethod(lambda f, *a: f(*a))}))
    bad = {"ok": False, "problems": ["見た目：下の枠の文字が左寄り"], "fix": "枠の中央に置く", "from_source": False, "wrong_text": ["見た目：off_center"]}
    good = {"ok": True, "problems": [], "fix": "", "from_source": False, "wrong_text": []}
    seen = []

    def review(path, **kw):
        seen.append(kw)
        return bad if len(seen) in (1, 3) else good
    monkeypatch.setattr(vr, "review", review)
    made = edit(client, d, sent)
    assert [c["instruction"] for c in brief] == ["左上の太陽を消して", "枠の中央に置く"] and all(kw["layout"] for kw in seen)
    assert BRIEF in made["full"] and store.load_library(d)["candidates"]["1"][-1]["label"] == "自動で直した案"

    def busy(*a, **k):
        if len(seen) == 3:
            material_routes.ACTIVE[("sample", "1")] = "next"
        return BRIEF
    monkeypatch.setattr(edit_brief, "write", busy)
    edit(client, d, sent, request_id="later")
    material_routes.ACTIVE.clear()
    assert len(seen) == 3 and len(sent) == 1  # 頼んだ1枚だけ。自動の1枚は描かない


# ---- 種類を変えた作り直し ----

def test_changing_the_kind_plans_the_scene_first(studio, sent, monkeypatch):
    client, root = studio
    asked = ai_answers(monkeypatch, form="flow", type="diagram", parts=["店の人"], image_text=["値上げ？"], prompt="A shop owner thinks 「値上げ？」.")
    d = job(root, scene())
    made = another(client, d, sent, target_type="illustration", instruction="先生は描かない",
                   candidate_id=store.load_library(d)["candidates"]["1"][-1]["id"])
    entry = made["entry"]
    assert entry["type"] == "illustration" and entry["allowed_terms"] == ["値上げ？"]  # 種類は、人が選んだまま
    assert "A shop owner thinks" in made["full"] and "3-5 connected elements" not in made["full"]
    assert "Editor request (highest priority" in made["full"] and entry["diagram_blueprint"]["plan"] == 1
    assert "先生は描かない" in asked[0] and "★1" in asked[0]


def test_a_scene_without_a_plan_gets_one_when_staff_ask_for_a_new_version(studio, sent, monkeypatch):
    client, root = studio
    asked = ai_answers(monkeypatch, form="person", type="illustration", prompt="A worried mother looks at a receipt.")
    row = scene(diagram_blueprint={}, prompt="", allowed_terms=[], route="illustration", type="illustration")
    made = another(client, job(root, row), sent)
    assert "A worried mother" in made["full"] and "NEW VERSION" not in made["full"] and len(asked) == 1


def test_when_no_plan_comes_back_the_old_request_is_used(studio, sent, monkeypatch):
    client, root = studio

    def down(*a, **k):
        raise RuntimeError("no answer")
    monkeypatch.setattr(prompter, "claude_query", down)
    d = job(root, scene())
    made = another(client, d, sent, target_type="illustration", candidate_id=store.load_library(d)["candidates"]["1"][-1]["id"])
    assert "Create one clear educational illustration" in made["full"] and made["entry"]["diagram_blueprint"] == {}


# ---- 見た目の見直し ----

def test_layout_problems_are_decided_by_code():
    found = layout_check.found(looks(OFF, {"kind": "uneven", "what": "札の高さ", "serious": False},
                                     {"kind": "touching", "what": "矢印が札に重なる", "serious": True},
                                     {"kind": "taste", "what": "もっと明るく", "serious": True}))
    assert found["kinds"] == ["off_center", "touching"]  # 中央ずれは必ず。ほかは、すぐ気づく物だけ。知らない種類は数えない
    assert found["problems"] == ["見た目：下の枠の文字が左寄り", "見た目：矢印が札に重なる"] and found["fix"].startswith("下の枠")
    assert layout_check.found(looks({"kind": "extra", "what": "飾りの線", "serious": False})) == {"kinds": [], "problems": [], "fix": ""}
    assert layout_check.found({"layout": "壊れた答え"}) == layout_check.found(None) == {"kinds": [], "problems": [], "fix": ""}
    assert "下の枠の文字が左寄り" in layout_check.found(looks(OFF, fix=""))["fix"]


def test_a_layout_problem_alone_asks_only_for_the_layout():
    answer = {"texts": [], "fix": "背景をもっと明るく", **looks(OFF)}
    result = vr.verdict(answer, script="", edited=False, layout=True)
    assert result["ok"] is False and result["fix"] == "下の枠の文字を枠の中央に置く" and result["from_source"] is False
    assert result["wrong_text"] == ["見た目：off_center"]
    assert vr.verdict(answer, script="", edited=False)["ok"] is True  # ほかのチャンネルは、答えに混ざっていても見ない


def test_the_review_asks_about_the_layout_only_when_told(tmp_path):
    Image.new("RGB", (64, 36), "white").save(tmp_path / "a.png")
    asked = []

    def generate(system, query, **kw):
        asked.append(query)
        return json.dumps({"texts": [], **looks(OFF)}, ensure_ascii=False), {}
    for source in (None, tmp_path / "a.png"):
        plain = vr.review(tmp_path / "a.png", sentence="{文}", instruction='"fix": " と書いて', source_path=source, generate=generate)
        tidy = vr.review(tmp_path / "a.png", sentence="{文}", instruction='"fix": " と書いて', source_path=source, generate=generate, layout=True)
        assert plain["ok"] is True and tidy["ok"] is False
        assert "見た目の基本" not in asked[-2] and layout_check.RULES_JA in asked[-1]
        assert json.loads(asked[-1].rsplit("JSON だけを返す:\n", 1)[1])["layout_fix"]  # 答えの形が壊れていない
    assert "並べ直した" in asked[-1] and "並べ直した" not in asked[-2]


def test_the_same_layout_is_not_fixed_again_when_staff_kept_the_first_image(tmp_path):
    store.save(tmp_path / material_autoreview.FILE, {"version": 1, "revision": 1, "reviews": {
        "before": {"wrong_text": ["見た目：off_center"], "redraw_id": "auto"}}})
    result = {"wrong_text": ["見た目：off_center"]}
    assert material_autoreview._repeats_known_text(tmp_path, {"id": "before"}, result)
    assert not material_autoreview._repeats_known_text(tmp_path, {"id": "before"}, {"wrong_text": ["見た目：gap"]})


def test_the_first_review_reads_the_layout_without_failing_the_meaning(tmp_path):
    Image.effect_noise((160, 90), 60).convert("RGB").save(tmp_path / "7.png")
    asked = []

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                asked.append(kw["messages"][0]["content"][-1]["text"])
                text = json.dumps({"ok": True, "reason": "伝わる", "issue_tags": [], "fix_hint": "", **looks(OFF)}, ensure_ascii=False)
                return type("R", (), {"content": [type("B", (), {"text": text})]})
    plain = verifier.verify_image(Client, tmp_path / "7.png", "文")
    tidy = verifier.verify_image(Client, tmp_path / "7.png", "文", layout=True)
    assert "layout" not in plain and "見た目の基本" not in asked[0] and layout_check.RULES_JA in asked[1]
    assert tidy["ok"] is True and tidy["layout"]["kinds"] == ["off_center"]


# ---- 最初の一括生成 ----

def seen_as(*rows, ok=True, **more):
    return {"ok": ok, "verified": True, "reason": "" if ok else "意味が違う", "fix_hint": "", "issue_tags": [], "style_ok": True, "style_score": 5,
            "layout": layout_check.found(looks(*rows)), **more}


@pytest.mark.parametrize("after, reason, kept", [
    (seen_as(), "見た目を直して確認済み", False),
    (seen_as(OFF), "1回直しても残った点: 見た目：下の枠の文字が左寄り", False),
    (seen_as(ok=False), "見た目を直すとほかの所が崩れたので元の画像のまま: 見た目：下の枠の文字が左寄り", True),
    (seen_as(style_ok=False), "見た目を直すとほかの所が崩れたので元の画像のまま: 見た目：下の枠の文字が左寄り", True),
    (seen_as(verified=False), "見た目：下の枠の文字が左寄り", True),
])
def test_a_layout_only_problem_is_fixed_on_the_same_picture(tmp_path, monkeypatch, after, reason, kept):
    pipe, results, targets, generated, _ = _setup_flag_check(tmp_path, monkeypatch, {(1, 1): seen_as(OFF), (1, 2): after})
    first = (pipe.images_dir / "1.png").read_bytes()
    pipe._flag_check_ai_images(results, targets, theme="T", keys=("g", "o"))
    [(prompts, kw)] = generated
    assert prompts[0]["edit_mode"] == "instruction_only" and prompts[0]["edit_brief"] == "下の枠の文字を枠の中央に置く"
    assert kw["edit_image_path"] == str(pipe.images_dir / "1.png")  # 描き直さず、その絵を直す
    row = pipe._rows_state[1]
    assert row["verify_reason"] == reason and row["status"] == "ok" and row["filename"] == "1.png"
    assert row["verify_status"] == ("pass" if "確認済み" in reason else "needs_fix")
    assert ((pipe.images_dir / "1.png").read_bytes() == first) is kept
    assert not (pipe.output_dir / "looks_after").exists() and pipe._rows_state[2]["verify_status"] == "pass"


def test_a_failed_fix_keeps_the_picture_and_the_number_of_fixes_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(plmod.SentencePipeline, "LOOKS_FIX_MAX", 2)
    diagrams = tuple({"index": n, "type": "diagram", "prompt": "D", "excerpt": "x", "allowed_terms": []} for n in (11, 12, 13))
    verdicts = {(n, 1): seen_as(OFF) for n in (1, 11, 12, 13)}
    pipe, results, targets, generated, _ = _setup_flag_check(tmp_path, monkeypatch, verdicts, gen_ok=False, extra_targets=diagrams)
    first = (pipe.images_dir / "11.png").read_bytes()
    pipe._verify_and_fix(results, targets, "g", "o", theme="T")
    pipe._flag_check_ai_images(results, targets, theme="T", keys=("g", "o"))
    assert len(generated) == 2  # 図解で上限まで使ったので、イラストは⚠だけ
    assert (pipe.images_dir / "11.png").read_bytes() == first
    for n in (1, 11, 12, 13):
        assert pipe._rows_state[n]["verify_status"] == "needs_fix" and pipe._rows_state[n]["verify_reason"] == "見た目：下の枠の文字が左寄り"


def test_a_stopped_job_fixes_nothing(tmp_path, monkeypatch):
    pipe, results, targets, generated, _ = _setup_flag_check(tmp_path, monkeypatch, {(1, 1): seen_as(OFF)})
    real = pipe._review_all

    def stop_after(*a, **k):
        done = real(*a, **k)
        monkeypatch.setattr(pipe, "_stopped", lambda: True)
        return done
    monkeypatch.setattr(pipe, "_review_all", stop_after)
    pipe._flag_check_ai_images(results, targets, keys=("g", "o"))
    assert generated == [] and pipe._rows_state[1]["verify_status"] == "needs_fix"
