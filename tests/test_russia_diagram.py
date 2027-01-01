"""ロシアの標準の図解を、図解スタジオと同じ作り方で素材スタジオの回にする（russia_diagram.py・2026-12-24）。

偽物にするのは、契約枠の AI（subscription_runtime.generate）と画像AI（image_client）だけ。ほかは本物の道を通す。
図解スタジオの原本とのつき合わせは test_zukai_port.py。
"""
import base64
import csv
import io
import json
import re
import sys
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import channel_diagrams
import image_errors
import job_control
import material_store as store
import material_vault
import russia_diagram as rd
import russia_materials
import subscription_runtime
from channel_styles import resolve_style
from image_files import STORAGE_FULL
from test_channel_diagrams import isolate, set_home
from test_materials import studio  # noqa: F401  土台（一時の保存先・ログイン）
from zukai_port import picture

SENTENCES = [  # 要所にする文と種類。4つ目は、AI が原稿と少し違う書き方で返す
    ("diagram", "第1章 鉄道の建設", "ロシアは1891年に、シベリア鉄道の建設を始めました。"),
    ("illustration", "第1章 鉄道の建設", "工事には、囚人や兵士も集められました。"),
    ("realphoto", "第2章 極東へ", "終点のウラジオストクには、大きな港があります。"),
    ("chart", "第2章 極東へ", "移民は10年で350万人に増えました。"),
    ("map", "第2章 極東へ", "鉄道は、モスクワからウラジオストクまで続きます。"),
]
MANUSCRIPT = "\n\n".join(["第1章 鉄道の建設", SENTENCES[0][2] + "国の東と西をつなぐ計画です。", SENTENCES[1][2],
                          "第2章 極東へ", SENTENCES[2][2], SENTENCES[3][2], SENTENCES[4][2]])
MAP_SPEC = {"focus": ["RUS"], "highlight": [{"a3": "RUS", "tone": "main"}], "labels": False,
            "pins": [{"name": "モスクワ", "country": "RUS", "lon": 37.62, "lat": 55.75},
                     {"name": "ウラジオストク", "country": "RUS", "lon": 131.89, "lat": 43.12}],
            "arrows": [{"from": "モスクワ", "to": "ウラジオストク", "tone": "main"}]}


def crowd(count):
    """同じ種類（イラスト）だけの要所と、その原稿。枚数の多い回を試す時に使う。"""
    sentences = [("illustration", "第1章", f"{n}番目の場面では、大勢の人が駅に集まります。") for n in range(1, count + 1)]
    return sentences, dict(manuscript_text="\n".join(text for _, _, text in sentences), target_count=str(count))


class Ai:
    """契約枠の AI の代わり。頼まれた中身を asked に残し、図解スタジオの AI と同じ形で答える。"""

    def __init__(self, sentences=SENTENCES, title="シベリア鉄道の建設"):
        self.sentences, self.title, self.asked, self.down, self.silent = sentences, title, [], set(), set()
        self.map = MAP_SPEC

    def __call__(self, system, query, **options):
        step = ("要所" if "図解資料にすべき箇所" in query or "追加で視覚化ポイント" in query else
                "設計" if "英文画像プロンプト" in query else "分析")
        self.asked.append(SimpleNamespace(step=step, system=system, query=query, **options))
        if step in self.down:
            raise subscription_runtime.SubscriptionUnavailable("契約枠が使えません")
        return json.dumps(getattr(self, "answer_" + {"分析": "analysis", "要所": "points", "設計": "design"}[step])(query),
                          ensure_ascii=False), {}

    def steps(self):
        return [call.step for call in self.asked]

    def answer_analysis(self, query):
        return {"title": self.title, "keywords": ["鉄道"], "sections": list(dict.fromkeys(s for _, s, _ in self.sentences)), "summary": ""}

    def answer_points(self, query):
        return [{"index": n, "excerpt": text, "section": section, "type": kind, "keypoint": text[:12],
                 "allowed_terms": [w for w in ("ロシア", "350万人", "モスクワ") if w in text],
                 **({"map_focus": "鉄道の始まりと終わり", "map_alt": "realphoto"} if kind == "map" else {})}
                for n, (kind, section, text) in enumerate(self.sentences, 1)]

    def answer_design(self, query):
        items = json.loads(query[query.index("視覚化ポイント:\n") + 9:query.index("\n]\n") + 2])
        return [self.design(item, "候補を型違い" in query, "候補を2案" in query) for item in items if item["index"] not in self.silent]

    def design(self, item, mixed, pair):
        made = {"index": item["index"], "prompt": f"{item['type']} of scene {item['index']}"}
        if item["type"] == "map":
            made["map_spec"] = self.map
        if pair:
            made["variants"] = [{"variant": v, "prompt": f"{made['prompt']} view {v}"} for v in "ab"]
        if mixed and item["type"] != "map":
            others = [t for t in ("diagram", "illustration", "realphoto") if t != item["type"]][:2 if item["index"] == 1 else 1]
            made["variants"] = [{"variant": v, "type": t, "prompt": f"{t} of scene {item['index']} view {v}"}
                                for v, t in zip("abc", [item["type"], *others])]
        return made


class Pictures:
    """画像AIの代わり。頼まれた中身を calls に残し、頼まれた大きさの絵を返す。fail に、失敗の文を決める関数を入れられる。"""

    def __init__(self):
        self.calls, self.drawn, self.fail, self.before = [], 0, (lambda call: None), (lambda call: None)

    def client(self, key):
        assert key == "fake-ROSHIA"
        return SimpleNamespace(images=SimpleNamespace(with_streaming_response=SimpleNamespace(
            generate=lambda **kw: self.stream("generate", kw), edit=lambda **kw: self.stream("edit", kw))))

    @contextmanager
    def stream(self, method, kw):
        """本物と同じ形：返事を待つ間は画像処理の枠を使わない（枠が1つの器でも、待っている間にほかの画面が動く）。"""
        reply = self.reply(method, kw)
        yield SimpleNamespace(parse=lambda: reply)

    def reply(self, method, kw):
        call = SimpleNamespace(method=method, **kw)
        self.before(call)
        self.calls.append(call)
        if error := self.fail(call):
            raise RuntimeError(error)
        self.drawn += 1  # calls を空にしても、同じ絵を2度返さない（同じ絵は1つの候補にまとめられる）
        width, height = map(int, call.size.split("x"))
        color = (self.drawn * 37 % 200 + 40, self.drawn % 200, 90)
        with io.BytesIO() as out, Image.new("RGB", (width, height), color) as picture_:
            picture_.save(out, "PNG")
            return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(out.getvalue()).decode(), url=None)])

    @staticmethod
    def scene(call):
        return re.search(r"scene (\d+)", call.prompt)[1]

    def scenes(self):
        """描く依頼の、場面の番号と種類。"""
        return sorted(re.search(r"(\w+) of scene (\d+)", call.prompt).group(2, 1) for call in self.calls)


@pytest.fixture
def russia(studio, monkeypatch):  # noqa: F811
    client, headers, root = studio
    monkeypatch.setenv("ZUKAI_ROSHIA_FIRST", "off")  # ここは保存・再開・採用の流れの試験。新しい最初の絵は test_russia_first_picture.py
    set_home(monkeypatch, "zukai")  # 切り替える前の形（印を戻した時も同じ）。切り替えた後は switched
    queue, ai, pictures, waits = isolate(monkeypatch), Ai(), Pictures(), []
    monkeypatch.setattr(subscription_runtime, "generate", ai)
    monkeypatch.setattr(rd, "image_client", pictures.client)
    monkeypatch.setattr(rd, "_rest", lambda p, seconds: waits.append(seconds) or p._stop_point())
    monkeypatch.setattr("generator.time", SimpleNamespace(sleep=lambda seconds: None, time=lambda: 0))
    monkeypatch.setattr(rd, "time", SimpleNamespace(sleep=waits.append))
    notices = []
    monkeypatch.setattr(app, "_post_notice", lambda *a, **kw: notices.append(a), raising=False)

    def start(expect=200, **values):
        body = dict({"studio_mode": "diagram", "channel_id": "roshia", "here": "1", "manuscript_text": MANUSCRIPT,
                     "target_count": "5", "candidate_mode": "single", "title": "第7回 シベリア",
                     "extra_instructions": "帝政期の服装で"}, **values)
        response = client.post("/start", headers=headers, data={k: v for k, v in body.items() if v is not None})
        assert response.status_code == expect, response.text
        return response

    def work():
        args, kw = queue.pop(0)
        app._run_pipeline_body(*args, **kw)

    def make(**values):
        """1回分を最後まで作り、その回のフォルダーを返す。"""
        d = root / "output" / start(**values).json["job_id"]
        work()
        return d

    def resume(d):
        args, error = app._build_resume_args(d.name)
        assert not error, error
        app._run_pipeline_body(*args)

    def post(d, path, **body):
        return client.post(f"/api/material-jobs/{d.name}/{path}", headers=headers, json=body)

    def variant(d, request_id, **body):
        lib = store.load_library(d)
        return client.post(f"/api/material-jobs/{d.name}/variant", headers=headers,
                           data=dict(request_id=request_id, revision=lib["revision"], **body))

    def adopt(d, *scenes, append=False):
        """場面ごとに、まだ採用していない最初の候補を採用する。"""
        assert post(d, "sync").status_code == 200
        for no in scenes:
            lib = store.load_library(d)
            taken = [lib["selections"].get(str(no)), *lib["additional_selections"].get(str(no), [])]
            candidate = next(c for c in lib["candidates"][str(no)] if c["id"] not in taken)
            result = post(d, "selection", no=no, revision=lib["revision"], action="append" if append else "select",
                          candidate_id=candidate["id"])
            assert result.status_code == 200, result.text

    def export(d, **extra):
        plan = client.get(f"/api/material-jobs/{d.name}/handoff").json
        return post(d, "export", revision=plan["material_revision"], selection_hash=plan["selection_hash"], **extra)

    return SimpleNamespace(client=client, headers=headers, root=root, queue=queue, ai=ai, pictures=pictures, waits=waits,
                           start=start, work=work, make=make, resume=resume, post=post, variant=variant, adopt=adopt, export=export,
                           notices=notices)


def saved(d, name="manifest.json"):
    return store.read(d / name)


def routes(d):
    return {row["no"]: [v["route"] for v in row["diagram_variants"]] for row in saved(d)["rows"]}


# ---- 作る ----

def test_five_types_are_made_the_way_the_diagram_studio_makes_them(russia):
    d = russia.make()
    state, manifest, context = saved(d, "job.json"), saved(d), saved(d, "material_context.json")
    assert state["status"] == "completed", state
    assert state["message"] == "図解完了　保存 5 / 予定 5 枚"
    # 要所・種類は AI が選んだ物のまま。1つの要所が1場面になる
    assert routes(d) == {1: ["diagram"], 2: ["illustration"], 3: ["realphoto"], 4: ["chart"], 5: ["map"]}
    assert [row["sentence"] for row in manifest["rows"]] == [text for _, _, text in SENTENCES]
    assert [row["chapter_title"] for row in manifest["rows"]] == [chapter for _, chapter, _ in SENTENCES]
    assert manifest["rows"][0]["block_text"] == SENTENCES[0][2] + "国の東と西をつなぐ計画です。"
    # 画像AIは4枚。地図は国境のデータで描き、画像代をかけない
    assert russia.pictures.scenes() == [("1", "diagram"), ("2", "illustration"), ("3", "realphoto"), ("4", "chart")]
    assert manifest["cost_audit"] == {"channel_id": "roshia", "ai_image_count": 4, "programmatic_render_count": 1, "planned_ai_images": 4}
    for call in russia.pictures.calls:
        photo = "realphoto of" in call.prompt
        assert (call.model, call.quality, call.size) == ("gpt-image-2.6-flare", "medium", "1536x864" if photo else "1536x1024")
        kind, no = re.search(r"(\w+) of scene (\d+)", call.prompt).groups()
        row = manifest["rows"][int(no) - 1]
        assert call.prompt == picture._build_full_prompt(f"{kind} of scene {no}", kind, row["allowed_terms"], False)
    for no in range(1, 6):
        with Image.open(d / "images" / f"{no}.png") as image:
            assert abs(image.width * 9 - image.height * 16) < 16
    # この回の設定として残す物。案件の設定は、画風を選んだ時の今までどおりの中身
    made_with = context["generation_settings"]
    assert made_with["diagram_options"] == {"target_count": 5, "candidate_mode": "single", "map_mode": "data", "channel": "russia",
                                            "style_id": "zukai_studio", "engine": "zukai", "trial": True}
    assert (made_with["provider"], made_with["openai_quality"], made_with["style_preset"]) == ("gpt-image", "medium", "zukai_roshia")
    assert made_with["type_providers"] == {} and made_with["user_instructions"] == "帝政期の服装で"
    assert context["profile"] == dict(resolve_style(app.get_channel("roshia"), "zukai_studio"), coverage_mode="scene")
    assert "fake-" not in json.dumps([context, manifest, state], ensure_ascii=False)


def test_the_ai_gets_only_this_instruction_and_the_worldview_of_the_diagram_studio(russia):
    d = russia.make()
    assert russia.ai.steps() == ["分析", "要所", "設計"]
    analysis, points, design = russia.ai.asked
    assert MANUSCRIPT in analysis.query and MANUSCRIPT in points.query
    channel = app.get_channel("roshia")["defaults"].get("user_instructions", "").strip()
    for call in (points, design):
        assert "帝政期の服装で" in call.query
        assert not channel or channel not in call.query  # チャンネルの指示は、図解スタジオでは渡していない
    assert "ロシア" in design.query and "【世界観】" in design.query
    assert all((call.tool, call.channel) == ("sentence", "roshia") for call in russia.ai.asked)
    assert "background" not in saved(d)["user_instructions"]


def test_the_instruction_reaches_the_ai_as_it_was_written(russia):
    """スタッフは毎回、決まった長い指示を貼る。図解スタジオと同じく、改行も字下げも長さも変えずに渡す。"""
    text = "帝政期の服装で。\r\n\r\n　・人物は大きく\r\n" + "背景に鉄道を入れる。" * 200
    d = russia.make(extra_instructions="  " + text + "\r\n")
    assert saved(d)["user_instructions"] == text and all(text in call.query for call in russia.ai.asked[1:])
    limit = channel_diagrams.ENGINE_HINT_MAX
    # 貼った指示の後ろを、欄が黙って切らない（長すぎれば、始める時に字数を添えて断る）
    page = russia.client.get("/materials/diagram?channel=russia&here=1").text
    assert "maxlength" not in page[page.index('id="diagram-hint"'):].split(">")[0]
    russia.start(extra_instructions="あ" * limit)
    assert "10,000字までです（いま10,001字）" in russia.start(400, extra_instructions="あ" * (limit + 1)).json["error"]
    # ブラウザーは改行を2文字で送る。画面で数えて上限に収まる指示を断らない
    russia.start(extra_instructions="いろは\r\n" * (limit // 4 - 1) + "いろはに")


def test_an_odd_answer_of_the_first_reading_does_not_stop_the_run(russia, monkeypatch):
    monkeypatch.setattr(russia.ai, "answer_analysis", lambda query: {"title": 7, "keywords": "鉄道", "sections": [1, {"a": 2}], "summary": None})
    d = russia.make()
    assert saved(d, "job.json")["status"] == "completed" and saved(d)["diagram_title"] == "7"


def test_titles_of_the_card_and_of_this_chapter_are_kept_apart(russia):
    d = russia.make()
    state, manifest = saved(d, "job.json"), saved(d)
    assert (state["title"], state["diagram_title"]) == ("第7回 シベリア", "シベリア鉄道の建設")
    assert (manifest["title"], manifest["diagram_title"]) == ("第7回 シベリア", "シベリア鉄道の建設")
    page = russia.client.get(f"/materials/jobs/{d.name}").text
    assert '第7回 シベリア<span class="own-title">シベリア鉄道の建設</span>' in page
    assert "第7回 シベリア｜シベリア鉄道の建設" in russia.client.get(f"/production-history/{d.name}").text
    assert app._job_done_message(d.name, state, [], None).count("第7回 シベリア｜シベリア鉄道の建設") == 1
    import restart_followup
    assert restart_followup._title(app, d, state) == "第7回 シベリア｜シベリア鉄道の建設"


def test_a_run_without_a_title_is_named_after_its_manuscript(russia):
    """題も案件カードも入れずに始める＝図解スタジオでのいつもの使い方。"""
    first = russia.root / "output" / russia.start(title=None).json["job_id"]
    project_id = saved(first, "material_context.json")["project_id"]
    # 1章目の題が決まる前に、次の章を頼んでおいても、案件の題は1章目で決まる
    chapter = dict(chapter_two(russia), title=None, card=None, project_id=project_id)
    second = russia.root / "output" / russia.start(**chapter).json["job_id"]
    russia.ai.sentences, russia.ai.title, russia.ai.down = SENTENCES, "シベリア鉄道の建設", {"設計"}
    russia.work()
    russia.ai.down = set()
    russia.resume(first)  # 設計で止まった後の続きでも、仮の題へ戻らない
    chapter_two(russia)
    russia.work()
    for d, own in ((first, "シベリア鉄道の建設"), (second, "日露戦争と補給")):
        for name in ("job.json", "manifest.json"):
            assert (saved(d, name)["title"], saved(d, name)["diagram_title"]) == ("シベリア鉄道の建設", own), (own, name)
        assert saved(d, "material_context.json")["title"] == "シベリア鉄道の建設" and "untitled" not in saved(d, "material_context.json")
    project = store.get_project(russia.root, project_id)
    assert project["title"] == "シベリア鉄道の建設" and "untitled" not in project and project["jobs"] == [first.name, second.name]
    assert "<h1>シベリア鉄道の建設</h1>" in russia.client.get(f"/materials/jobs/{first.name}").text
    assert '<h1>シベリア鉄道の建設<span class="own-title">日露戦争と補給</span></h1>' in russia.client.get(f"/materials/jobs/{second.name}").text


@pytest.mark.parametrize("mode,expected", [
    ("pair", {1: ["diagram"] * 2, 2: ["illustration"] * 2, 3: ["realphoto"] * 2, 4: ["chart"] * 2, 5: ["map"]}),
    ("mixed", {1: ["diagram", "illustration", "realphoto"], 2: ["illustration", "diagram"], 3: ["realphoto", "diagram"],
               4: ["chart", "diagram"], 5: ["map"]}),
])
def test_candidate_modes_follow_the_designs(russia, mode, expected):
    d = russia.make(candidate_mode=mode)
    assert routes(d) == expected
    manifest = saved(d)
    count = sum(map(len, expected.values()))
    assert (manifest["images_saved"], manifest["images_planned"], len(russia.pictures.calls)) == (count, count, count - 1)
    # 絵の番号＝場面＋案×場面の数。片付け・書き出し・要修正メモが、この番号で結び付いている
    for row in manifest["rows"]:
        assert [v["filename"] for v in row["diagram_variants"]] == [f"{row['no'] + 5 * i}.png" for i in range(len(expected[row["no"]]))]
        assert row["filename"] == f"{row['no']}.png" and row["status"] == "ok"
    views = {call.prompt.split("Content to visualize:\n")[1] for call in russia.pictures.calls}
    assert len(views) == count - 1  # どの案も違う指示で描く
    russia.adopt(d)
    lib = store.load_library(d)
    assert {int(no): [c["route"] for c in found] for no, found in lib["candidates"].items()} == expected


def test_words_differing_from_the_manuscript_are_kept_and_marked(russia):
    russia.ai.sentences = [("diagram", "第1章 鉄道の建設", "ロシアは、１８９１年にシベリア鉄道の建設を始めました"),
                           ("illustration", "第1章 鉄道の建設", "工事には多くの人が集められた。")]
    d = russia.make(target_count="2")
    first, second = saved(d)["rows"]
    assert "unmatched" not in first and first["block_text"].endswith("計画です。")  # 記号・全角の違いは同じ文とみなす
    assert second["unmatched"] is True and second["block_text"] == second["sentence"]
    assert "原稿と一字一句が同じでない抜粋が 1 か所あります" in json.dumps(saved(d, "logs.json"), ensure_ascii=False)


def test_missing_designs_are_drawn_simply_and_said_so(russia):
    russia.ai.silent = {2}
    d = russia.make()
    row = saved(d)["rows"][1]
    assert row["prompt_fallback"] is True and row["diagram_variants"][0]["notes"] == [picture.FALLBACK_NOTE]
    assert "簡易の指示で描いた絵 1 枚" in saved(d, "job.json")["message"]
    russia.adopt(d)
    assert store.load_library(d)["candidates"]["2"][0]["notes"] == [picture.FALLBACK_NOTE]
    assert russia.ai.steps() == ["分析", "要所", "設計", "設計"]  # 返らなかった物は、もう1回だけ頼む


@pytest.mark.parametrize("step", ["分析", "要所", "設計"])
def test_no_picture_is_bought_when_the_ai_is_silent(russia, step):
    russia.ai.down = {step}
    d = russia.make()
    state = saved(d, "job.json")
    assert state["status"] == "error" and "画像の料金はかかっていません" in json.dumps(state, ensure_ascii=False)
    assert not russia.pictures.calls and not (d / rd.PLAN).exists() and not (d / "manifest.json").exists()
    # 戻った後は、済んだ所（要所の選び出し）をやり直さずに続ける
    russia.ai.down, russia.ai.asked = set(), []
    russia.resume(d)
    assert saved(d, "job.json")["status"] == "completed" and len(russia.pictures.calls) == 4
    assert russia.ai.steps() == (["設計"] if step == "設計" else ["分析", "要所", "設計"])


# ---- 描く時の失敗と続き ----

def test_a_brief_failure_is_drawn_again_once_after_the_others(russia):
    broken = []

    def fail(call):
        if "scene 2" in call.prompt and len(broken) < rd.ATTEMPTS:
            broken.append(call)
            return "Request timed out."
    russia.pictures.fail = fail
    d = russia.make()
    assert saved(d)["images_saved"] == 5 and len(broken) == 3
    assert [scene for scene, _ in russia.pictures.scenes()].count("2") == 4  # 3回失敗し、ほかが終わった後の1回で描けた
    assert app.SentencePipeline.REDO_WAIT in russia.waits
    assert saved(d)["rows"][1]["status"] == "ok" and not saved(d)["rows"][1]["error"]


@pytest.mark.parametrize("error,tries", [
    ("Error code: 400 - Your request was rejected by the safety system. moderation_blocked", 1),
    ("Error code: 429 - " + "You exceeded your current quota, please check your plan and billing details. " * 4 + "insufficient_quota", 1),
])
def test_failures_that_will_not_heal_are_not_tried_again(russia, error, tries):
    russia.pictures.fail = lambda call: error if "scene 1" in call.prompt else None
    d = russia.make()
    manifest = saved(d)
    assert [scene for scene, _ in russia.pictures.scenes()].count("1") == tries
    assert (manifest["images_saved"], manifest["failed"]) == (4, 1)
    assert manifest["rows"][0]["status"] == "failed" and manifest["rows"][0]["error"]
    assert app.SentencePipeline.REDO_WAIT not in russia.waits


def test_many_failures_are_left_for_people(russia):
    russia.ai.sentences, form = crowd(8)
    russia.pictures.fail = lambda call: None if "scene 1" in call.prompt else "Request timed out."
    d = russia.make(**form)
    drawn = saved(d)["images_saved"]
    assert drawn == 1 and len(russia.pictures.calls) == 1 + 7 * rd.ATTEMPTS
    assert app.SentencePipeline.REDO_WAIT not in russia.waits


def test_a_run_without_a_single_picture_is_not_called_finished(russia):
    """1枚も無いのに「完了」と知らせない。設計は残り、直った後に続きから描ける（図解スタジオと同じ）。"""
    russia.ai.sentences, form = crowd(6)
    russia.pictures.fail = lambda call: "Error code: 429 - insufficient_quota"
    d = russia.make(**form)
    state = saved(d, "job.json")
    assert state["status"] == "error" and state["message"] == (
        "画像を1枚も作れませんでした。画像AIの利用枠（料金）の上限に達しています。社長に知らせてください。"
        "設計は残っているので、「残りの生成を再開」で続きから作れます。")
    assert not (d / "manifest.json").exists() and len(russia.pictures.calls) == 6
    assert [row["status"] for row in saved(d, "rows_progress.json")["rows"]] == ["failed"] * 6
    asked, russia.pictures.fail = len(russia.ai.asked), lambda call: None
    russia.resume(d)
    assert saved(d, "job.json")["status"] == "completed" and saved(d)["images_saved"] == 6
    assert len(russia.ai.asked) == asked  # 設計はやり直さない


def test_fewer_places_than_asked_are_told(russia, monkeypatch):
    monkeypatch.setattr(russia.ai, "answer_points", lambda query, real=russia.ai.answer_points: [] if "追加で視覚化" in query else real(query))
    d = russia.make(target_count="40")
    assert saved(d, "job.json")["message"] == "図解完了　保存 5 / 予定 5 枚。頼んだ40か所のうち、原稿から選べたのは5か所でした"


def test_one_of_the_candidates_may_fail(russia):
    """2案のうち1案だけ描けなくても「全部できた」に見えない。数と理由を、画面にも知らせにも出す。"""
    russia.pictures.fail = lambda call: "moderation_blocked" if "scene 1 view a" in call.prompt else None
    d = russia.make(candidate_mode="pair")
    row, why = saved(d)["rows"][0], image_errors.plain("moderation_blocked")
    assert row["status"] == "ok" and row["filename"] == "6.png" and row["error"] == "1案は描けませんでした。" + why
    assert "moderation_blocked" in row["variant_error"]  # 元の文も残す
    shown = russia.client.get(f"/api/rows/{d.name}").json["rows"]
    assert shown[0]["error"] == row["error"] and not any(r["error"] or r["variant_error"] for r in shown[1:])
    state = saved(d, "job.json")
    assert (state["images_saved"], state["images_planned"], state["ai_missing"]) == (8, 9, 1)
    body = app._job_done_message(d.name, state, saved(d, "rows_progress.json")["rows"], None)
    assert "画像 8 枚（予定 9 枚）・描けなかった 1 枚" in body and f"描けなかった理由：{why}（№1）" in body
    russia.adopt(d, 1)
    assert store.handoff(d)["rows"][0]["asset"]["route"] == "diagram"
    assert first_of(d, 1)["label"] == "図解・第2案"  # 残った絵の番号は、計画の案の番号のまま


def test_a_full_run_tells_only_its_pictures(russia):
    d = russia.make(candidate_mode="pair")
    body = app._job_done_message(d.name, saved(d, "job.json"), saved(d, "rows_progress.json")["rows"], None)
    assert "画像 9 枚（予定 9 枚）\n" in body and "描けなかった" not in body


def test_opening_the_library_while_drawing_keeps_the_numbers_of_the_candidates(russia):
    """2案目が先にできた時に素材選びを開いても、同じ「第1案」が2つ並ばない。"""
    seen = []

    def look(call):
        if "scene 1 view a" in call.prompt and not seen:
            d, limit = russia.root / "output" / running[0], time.monotonic() + 30
            while not (d / "images" / "6.png").exists() or not saved(d, "rows_progress.json")["rows"][0].get("diagram_variants"):
                assert time.monotonic() < limit, "2案目の絵ができない"
                threading.Event().wait(0.01)
            assert russia.post(d, "sync").status_code == 200
            seen.append([c["label"] for c in store.load_library(d)["candidates"]["1"]])
    russia.pictures.before = look
    running = [russia.start(candidate_mode="pair").json["job_id"]]
    russia.work()
    d = russia.root / "output" / running[0]
    russia.adopt(d)
    assert seen == [["図解・第2案"]]
    assert sorted(c["label"] for c in store.load_library(d)["candidates"]["1"]) == ["図解・第1案", "図解・第2案"]


# ---- 画像AIが止まった時・描けなかった絵 ----

def test_a_dead_picture_ai_stops_the_run_and_only_the_rest_is_drawn_later(russia):
    """返事が来ないまま全部を頼み続けると、作る枠を何時間もふさぎ、ほかのチャンネルも待つ。"""
    russia.ai.sentences, form = crowd(40)
    russia.pictures.fail = lambda call: "Request timed out." if russia.pictures.drawn >= 10 else None
    russia.pictures.before = lambda call: russia.pictures.drawn >= 10 and threading.Event().wait(0.05)  # 本物は1回3分待つ
    d = russia.make(**form)
    state, drawn = saved(d, "job.json"), {p.name for p in (d / "images").glob("*.png")}
    assert state["status"] == "error" and state["message"].startswith("画像AIから8枚続けて絵が返らないため、画像づくりを止めました。")
    assert "返事が時間内に届きませんでした" in state["message"] and state["message"].endswith("足りない絵だけを作ります。")
    assert 10 <= len(drawn) < 16 and len(russia.pictures.calls) <= 10 + rd.ATTEMPTS * (rd.OUTAGE + 8)
    asked, russia.pictures.calls, russia.pictures.fail = len(russia.ai.asked), [], lambda call: None
    russia.resume(d)
    assert saved(d, "job.json")["status"] == "completed" and saved(d)["images_saved"] == 40
    assert len(russia.pictures.calls) == 40 - len(drawn) and len(russia.ai.asked) == asked


@pytest.mark.parametrize("error,every", [("moderation_blocked", 1), ("Request timed out.", 2)])
def test_refused_or_scattered_failures_do_not_stop_the_run(russia, error, every):
    """安全の決まりで断られた絵は、その絵だけの理由。間に1枚でも描ければ、画像AIは動いている。"""
    russia.ai.sentences, form = crowd(24)
    russia.pictures.fail = lambda call: error if int(russia.pictures.scene(call)) <= 20 and int(russia.pictures.scene(call)) % every == 0 else None
    d = russia.make(**form)
    assert saved(d, "job.json")["status"] == "completed" and saved(d)["images_saved"] == 24 - 20 // every


def press_again(russia, d):
    """進捗の画面の「描けなかった ◯ 枚だけを描く」を押して、終わるまで動かす。"""
    answer = russia.post(d, "resume")
    assert answer.status_code == 200, answer.text
    russia.work()


@pytest.mark.parametrize("mode,lost", [("single", 2), ("pair", 3)])
def test_only_the_missing_pictures_of_a_finished_run_are_drawn_by_the_same_design(russia, monkeypatch, mode, lost):
    """図解スタジオの「未生成分だけ再生成」。できた絵・採用・足した候補はそのまま。"""
    gone = [f"scene {n}" + (" view b" if mode == "pair" else "") for n in (1, 2, 3)[:lost]]
    russia.pictures.fail = lambda call: "Request timed out." if any(re.search(name + r"\b", call.prompt) for name in gone) else None
    d = russia.make(candidate_mode=mode)
    assert saved(d, "job.json")["status"] == "completed" and saved(d, "job.json")["ai_missing"] == lost
    russia.adopt(d, 4, 5)
    russia.pictures.fail = lambda call: None
    assert russia.variant(d, "more", kind="generate", no=4, count=1).status_code == 200
    assert russia.client.get(f"/api/material-jobs/{d.name}").json["undrawn"] == lost
    before, plan = store.load_library(d), (d / rd.PLAN).read_bytes()
    kept = {p.name: p.read_bytes() for p in (d / "images").glob("*.png")}
    russia.pictures.calls, russia.ai.asked = [], []
    press_again(russia, d)
    assert not russia.ai.asked and len(russia.pictures.calls) == lost and (d / rd.PLAN).read_bytes() == plan
    assert all((d / "images" / name).read_bytes() == data for name, data in kept.items())
    manifest, state = saved(d), saved(d, "job.json")
    assert state["status"] == "completed" and state["ai_missing"] == 0 and manifest["images_saved"] == manifest["images_planned"]
    assert not any(row["error"] or row["variant_error"] for row in manifest["rows"])
    assert russia.post(d, "sync").status_code == 200
    after = store.load_library(d)
    assert after["selections"] == before["selections"]
    assert all({c["id"] for c in found} <= {c["id"] for c in after["candidates"][no]} for no, found in before["candidates"].items())
    assert sum(map(len, after["candidates"].values())) == manifest["images_planned"] + 1
    # 足りない絵が無くなれば、もう押せない
    assert russia.post(d, "resume").status_code == 409 and russia.client.get(f"/api/material-jobs/{d.name}").json["undrawn"] == 0
    assert app._build_resume_args(d.name)[1] == "このジョブは完了済みです（再開は不要）"


def lacking(russia, monkeypatch, lost="123"):
    """画像AIの絵が足りないまま完成し、残りの場面は採用まで済んだ回。"""
    russia.pictures.fail = lambda call: "Request timed out." if russia.pictures.scene(call) in lost else None
    d = russia.make()
    assert saved(d, "job.json")["status"] == "completed" and saved(d, "job.json")["ai_missing"] == len(lost)
    russia.adopt(d, *[no for no in range(1, 6) if str(no) not in lost])
    russia.pictures.fail = lambda call: None
    monkeypatch.setattr(rd, "effective_concurrency", lambda count: 1)
    return d


def whole(d, drawn):
    """完成した回として、記録がそろっているか。drawn は、描けている画像AIの絵の枚数（5か所のうち4枚が画像AI）。"""
    state, manifest = saved(d, "job.json"), saved(d)
    assert (state["status"], state["ai_missing"], state["images_saved"], state["percent"]) == ("completed", 4 - drawn, drawn + 1, 100), state
    assert manifest["completed_at"] and manifest["cost_audit"]["ai_image_count"] == drawn and manifest["cost_audit"]["programmatic_render_count"] == 1
    assert (manifest["generated"], manifest["failed"], manifest["images_planned"]) == (drawn + 1, 4 - drawn, 5)
    assert saved(d, "rows_progress.json")["rows"] == manifest["rows"]
    for row in manifest["rows"]:
        there = (d / "images" / f"{row['no']}.png").is_file()
        assert (row["status"], bool(row["filename"]), bool(row["error"])) == (("ok", True, False) if there else ("failed", False, True))
    with open(d / "result.csv", encoding="utf-8-sig", newline="") as out:
        assert len(list(csv.reader(out))) == 6
    return state["message"]


@pytest.mark.parametrize("when,drawn,said", [
    ("waiting", 1, "図解完了　保存 2 / 予定 5 枚。残りの絵は、描き始める前に止めました。"),
    ("drawing", 2, "図解完了　保存 3 / 予定 5 枚。残りの絵は、途中で止めました。"),
    ("outage", 1, "直ってから「描けなかった 3 枚だけを描く」を押すと、足りない絵だけを作ります。"),
    ("queue", 1, "図解完了　保存 2 / 予定 5 枚。残りの絵は、順番待ちの途中で止まりました。"),
])
def test_a_finished_run_stays_finished_when_the_rest_is_not_drawn(switched, monkeypatch, when, drawn, said):
    """選び終えて書き出せる回が、残りを描くのを止めただけで「未完」に落ち、書き出せなくなっていた。"""
    russia = switched
    d = lacking(russia, monkeypatch)
    library, plan = store.load_library(d), (d / rd.PLAN).read_bytes()
    if when == "drawing":
        russia.pictures.before = lambda call: job_control.request(d)
    if when == "outage":
        monkeypatch.setattr(rd, "OUTAGE", 2)
        russia.pictures.fail = lambda call: "Request timed out."
    assert russia.post(d, "resume").status_code == 200
    (args, kw), = russia.queue
    russia.queue.clear()
    if when == "waiting":
        job_control.request(d)
    if when == "queue":
        busy = threading.Lock()
        with busy, monkeypatch.context() as patch, pytest.raises(OSError):
            patch.setattr(app, "_GENERATION_SLOT", busy)  # ほかの回が動いている
            patch.setattr(app, "_queue_message", lambda job_id: (_ for _ in ()).throw(OSError("disk")))
            app._run_pipeline_thread(*args, **kw)
    else:
        app._run_pipeline_thread(*args, **kw)
    assert whole(d, drawn).endswith(said) and "残りの生成を再開" not in saved(d, "job.json")["message"]
    assert not job_control.requested(d) and (d / rd.PLAN).read_bytes() == plan
    # 自分で止めた時は知らせない。描けなかった時は、何枚足りないかと理由を知らせる
    assert len(russia.notices) == (when == "outage")
    if russia.notices:
        assert "描けなかった 3 枚" in russia.notices[0][1] and "止まりました" not in russia.notices[0][1].split("\n")[0]
    # 採用はそのまま。途中までに描けた絵は候補に加わり、書き出しもできる
    assert russia.post(d, "sync").status_code == 200
    after = store.load_library(d)
    assert after["selections"] == library["selections"]
    assert [no for no in "123" if after["candidates"].get(no)] == (["1"] if when == "drawing" else [])
    assert russia.export(d).status_code == 200
    # もう一度押せば、残りだけを描いて全部そろう
    seen = []
    russia.pictures.before, russia.pictures.fail, russia.pictures.calls = lambda call: seen.append(saved(d, "job.json")["message"]), lambda call: None, []
    press_again(russia, d)
    assert seen[0] == f"図解を生成中（{drawn + 1}/5枚）"  # 1枚目を待つ間、要所を選び直しているように見せない
    assert whole(d, 4) == "図解完了　保存 5 / 予定 5 枚" and len(russia.pictures.calls) == 4 - drawn


def test_the_button_for_missing_pictures_goes_away_once_the_scenes_were_made_by_hand(russia, monkeypatch):
    d = lacking(russia, monkeypatch, "12")
    missing = lambda: russia.client.get(f"/api/status/{d.name}").json["ai_missing"]
    assert missing() == 2
    assert russia.variant(d, "by-hand-1", kind="generate", no=1, count=1).status_code == 200
    assert missing() == 1  # 場面2が、まだ残っている
    assert russia.variant(d, "by-hand-2", kind="generate", no=2, count=1).status_code == 200
    assert missing() == 0 and saved(d, "job.json")["ai_missing"] == 2  # 記録は変えない
    for broken in ("{", "[]", "{}"):  # 採用の記録を読めない時も、進み具合の画面は止めない
        (d / "material_library.json").write_text(broken, "utf-8")
        assert missing() == 2, broken


def test_a_scene_made_by_hand_is_not_bought_again(russia, monkeypatch):
    """描けなかった2場面のうち1つを素材選びで作り直した後は、残りの1枚だけを描く。"""
    d = lacking(russia, monkeypatch, "12")
    before = saved(d)["rows"][0]["error"]
    assert russia.variant(d, "by-hand-1", kind="generate", no=1, count=1).status_code == 200
    russia.pictures.calls = []
    press_again(russia, d)
    assert [russia.pictures.scene(call) for call in russia.pictures.calls] == ["2"]
    assert whole(d, 3) == "図解完了　保存 4 / 予定 5 枚" and saved(d)["rows"][0]["error"] == before
    assert russia.client.get(f"/api/status/{d.name}").json["ai_missing"] == 0  # もう描く物は無い
    assert russia.post(d, "sync").status_code == 200
    assert [len(store.load_library(d)["candidates"][no]) for no in "12"] == [1, 1]


def wait_until(ready, seconds=10):
    """別の流れが付ける記録を待つ。混んだ機械でも、順番の前後で落ちないように。"""
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "記録が付かないまま時間切れ"
        time.sleep(0.01)


def test_the_second_design_is_drawn_after_the_server_stopped_between_the_two(russia, monkeypatch):
    """2案とも描けなかった場面を描き直す途中で落ちた時。素材選びが取り込んだ1案目を「人が作った物」と見て、2案目を飛ばしていた。"""
    import deploy_guard
    russia.pictures.fail = lambda call: "Request timed out." if russia.pictures.scene(call) == "1" else None
    d = russia.make(candidate_mode="pair")
    assert saved(d, "job.json")["ai_missing"] == 2
    monkeypatch.setattr(rd, "effective_concurrency", lambda count: 1)
    russia.pictures.fail, russia.pictures.calls = (lambda call: None), []

    def stop_before_the_second(call):
        if russia.pictures.calls:
            wait_until(lambda: store.source_rows(d)[0].get("diagram_variants"))  # 1案目の記録は、描く流れとは別に付く
            assert russia.post(d, "sync").status_code == 200  # 作っている途中に開いた素材選び
            raise KeyboardInterrupt
    russia.pictures.before = stop_before_the_second
    with pytest.raises(KeyboardInterrupt):
        press_again(russia, d)
    assert len(store.load_library(d)["candidates"]["1"]) == 1
    assert deploy_guard.interrupt_orphaned_jobs(russia.root / "output") == [d.name]
    app._jobs.clear()
    russia.pictures.before, russia.pictures.calls = (lambda call: None), []
    press_again(russia, d)
    assert [re.search(r"scene 1 view (\w)", call.prompt)[1] for call in russia.pictures.calls] == ["b"]
    state = saved(d, "job.json")
    assert (state["ai_missing"], state["message"]) == (0, "図解完了　保存 9 / 予定 9 枚"), state


def test_a_finished_run_is_kept_when_the_rest_cannot_even_start(russia, monkeypatch):
    d = lacking(russia, monkeypatch, "12")
    before = {name: (d / name).read_bytes() for name in ("manifest.json", "rows_progress.json")}

    def refuse():
        raise RuntimeError("can't start new thread")
    with monkeypatch.context() as patch:
        patch.setattr(app, "threading", SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=refuse)))
        assert russia.post(d, "resume").status_code == 503
    assert whole(d, 2).endswith("。残りの絵を描き始められませんでした。")
    # 前の完成の記録を控えに回せない時も、回す直前にサーバーが落ちた時も、完成した回のまま
    import deploy_guard
    real = app.os.replace
    for error in (OSError("disk"), KeyboardInterrupt()):
        def replace(source, target):
            if Path(target).name == rd.BEFORE:
                raise error
            return real(source, target)
        with monkeypatch.context() as patch:
            patch.setattr(app.os, "replace", replace)
            if isinstance(error, OSError):
                assert russia.post(d, "resume").status_code == 503
            else:
                with pytest.raises(KeyboardInterrupt):
                    app._resume_job(d.name, "", {"completed"})
        if not isinstance(error, OSError):
            assert saved(d, "job.json")["status"] == "queued" and deploy_guard.interrupt_orphaned_jobs(russia.root / "output") == []
            app._jobs.clear()
        assert whole(d, 2) == "図解完了　保存 3 / 予定 5 枚" and not russia.queue
    # 待っている間に、公開から30日の片付けが終わった回。消した絵を描き直さない
    import production_history
    with monkeypatch.context() as patch:
        patch.setattr(production_history, "retired", lambda folder: True)
        assert app._resume_job(d.name, "", {"completed"})[1] == 410
    assert saved(d, "job.json")["status"] == "completed" and not russia.queue
    # 計画を読めない時は、前の完成の記録だけを戻す
    russia.post(d, "resume")
    russia.queue.clear()
    (d / rd.PLAN).write_text("{", encoding="utf-8")
    assert rd.back_to_finished(d)["ai_missing"] == 2 and saved(d)["images_saved"] == 3
    assert rd.back_to_finished(d) is None  # 完成の記録がある回には、何もしない
    assert [json.loads(data)["rows"] for data in before.values()] == [saved(d, name)["rows"] for name in before]


@pytest.mark.parametrize("broken", ["{", "[]", "{}", "null"])
def test_a_broken_record_never_leaves_the_run_neither_finished_nor_stopped(switched, monkeypatch, broken):
    """前の完成の記録が壊れていて戻せない時は、止まった回として残し、続きから完成できる。"""
    russia = switched
    d = lacking(russia, monkeypatch, "12")
    assert russia.post(d, "resume").status_code == 200
    (d / rd.BEFORE).write_text(broken, encoding="utf-8")
    job_control.request(d)
    (args, kw), = russia.queue
    russia.queue.clear()
    app._run_pipeline_thread(*args, **kw)
    assert saved(d, "job.json")["status"] == "cancelled" and not (d / "manifest.json").exists()
    press_again(russia, d)
    assert whole(d, 4) == "図解完了　保存 5 / 予定 5 枚"


@pytest.mark.parametrize("case", ["cannot go on", "told to stop", "goes on"])
def test_a_restart_while_drawing_the_rest_never_unfinishes_the_run(switched, monkeypatch, case):
    import deploy_guard
    import restart_followup
    russia = switched
    d = lacking(russia, monkeypatch, "12")
    monkeypatch.setattr(restart_followup, "_wait_until_started", lambda *a: None)
    assert russia.post(d, "resume").status_code == 200
    russia.queue.clear()  # 描き始める前に、サーバーが入れ替わった
    if case == "told to stop":
        app._set_job_state(d.name, cancel_requested_at=store.now())
    assert deploy_guard.interrupt_orphaned_jobs(russia.root / "output") == [d.name]
    app._jobs.clear()
    assert saved(d, "job.json")["status"] == "interrupted"
    done = restart_followup.follow_up(app, sleep=lambda seconds: None, resume=case != "cannot go on")
    if case == "goes on":
        assert done == [(d.name, "resumed")] and saved(d, "job.json")["status"] == "queued"
        russia.work()
        assert whole(d, 4) and not russia.notices
        assert "続きを自動で始めました" in (d / "logs.json").read_text(encoding="utf-8")
        before = (d / "job.json").read_bytes(), len(russia.pictures.calls)
        assert restart_followup.follow_up(app, sleep=lambda seconds: None) == []
        assert before == ((d / "job.json").read_bytes(), len(russia.pictures.calls))
        assert not russia.notices and not russia.queue
        return
    message = whole(d, 2)
    if case == "told to stop":
        assert done == [(d.name, "cancelled")] and message.endswith("残りの絵は、途中で止めました。") and not russia.notices
        return
    assert message.endswith("残りの絵は、自動では描きませんでした（更新の準備が続いています）。")
    (_, body, _), = russia.notices
    assert "完成した回のままです。描けなかった絵は、まだ描いていません" in body and "止まったまま" not in body
    assert "完成した回のままです" in (d / "logs.json").read_text(encoding="utf-8")


def test_other_finished_runs_cannot_be_started_again(russia, monkeypatch):
    """片付けた回・全部描けた回・ほかの作り方の回では、押しても何も始まらない。"""
    d = russia.make()
    russia.pictures.calls = []
    assert russia.post(d, "resume").status_code == 409
    assert russia.client.post(f"/api/resume/{d.name}", headers=russia.headers).status_code == 409
    app._set_job_state(d.name, ai_missing=2)
    import production_history
    monkeypatch.setattr(production_history, "retired", lambda folder: Path(folder).name == d.name)
    assert russia.post(d, "resume").status_code in (404, 409, 410)
    assert not russia.queue and not russia.pictures.calls and saved(d, "job.json")["status"] == "completed"


def test_continuing_buys_only_the_missing_pictures(russia):
    d = russia.make(candidate_mode="pair")
    (d / "manifest.json").unlink()
    (d / "images" / "7.png").unlink()
    kept = {p.name: p.read_bytes() for p in (d / "images").glob("*.png")}
    plan = (d / rd.PLAN).read_bytes()
    russia.pictures.calls, russia.ai.asked = [], []
    russia.resume(d)
    assert russia.pictures.scenes() == [("2", "illustration")] and not russia.ai.asked
    assert saved(d)["images_saved"] == 9 and (d / rd.PLAN).read_bytes() == plan
    assert all((d / "images" / name).read_bytes() == data for name, data in kept.items())


def test_notes_of_a_map_survive_a_restart(russia, monkeypatch):
    said = ["「旅順」は位置を確かめられなかったため、載せていません"]
    real = rd.draw_map
    monkeypatch.setattr(rd, "draw_map", lambda item, path: (*real(item, path)[:2], said))
    d = russia.make()
    assert saved(d)["rows"][4]["diagram_variants"][0]["notes"] == said
    (d / "manifest.json").unlink()
    monkeypatch.setattr(rd, "draw_map", lambda *a: pytest.fail("描けている地図を描き直した"))
    russia.resume(d)
    variant = saved(d)["rows"][4]["diagram_variants"][0]
    assert variant["notes"] == said and variant["attribution"] == rd.MAP_CREDIT
    # 描いた直後、記録に入れる前に落ちた回は、断り書きが無い。料金のかからない地図だけを描き直して、断り書きをそろえる
    (d / "manifest.json").unlink()
    progress = saved(d, "rows_progress.json")
    progress["rows"][4].pop("diagram_variants")
    store.save(d / "rows_progress.json", progress)
    monkeypatch.setattr(rd, "draw_map", lambda item, path: (*real(item, path)[:2], said))
    russia.pictures.calls = []
    russia.resume(d)
    assert saved(d)["rows"][4]["diagram_variants"][0]["notes"] == said and not russia.pictures.calls


def test_a_map_is_never_replaced_by_a_paid_picture(russia, monkeypatch):
    monkeypatch.setattr(rd, "draw_map", lambda item, path: (False, "描く国や地点を特定できませんでした", []))
    d = russia.make()
    row = saved(d)["rows"][4]
    assert row["status"] == "failed" and row["error"] == "描く国や地点を特定できませんでした" and not row["filename"]
    assert len(russia.pictures.calls) == 4


def test_stop_keeps_what_was_drawn_and_continues_later(russia):
    russia.ai.sentences, form = crowd(12)
    stopped = []

    def stop(call):
        if not stopped:
            stopped.append(job_control.request(Path(app.OUTPUT_DIR) / running[0]))
    russia.pictures.before = stop
    running = [russia.start(**form).json["job_id"]]
    russia.work()
    d = russia.root / "output" / running[0]
    first = len(russia.pictures.calls)
    assert saved(d, "job.json")["status"] == "cancelled" and first < 12
    assert len(list((d / "images").glob("*.png"))) == first and not (d / "manifest.json").exists()
    job_control.clear(d)
    russia.resume(d)
    assert saved(d, "job.json")["status"] == "completed" and len(russia.pictures.calls) == 12


def test_stop_before_the_ai_answers(russia):
    d = russia.root / "output" / russia.start().json["job_id"]
    job_control.request(d)
    try:
        russia.work()
        assert not russia.ai.asked and not russia.pictures.calls and saved(d, "job.json")["status"] == "cancelled"
    finally:
        job_control.clear(d)


def test_full_storage_stops_before_paying_and_can_continue(russia, monkeypatch):
    level = {"now": "ok"}
    monkeypatch.setattr(store, "storage_status", lambda path: {"level": level["now"]})
    russia.pictures.before = lambda call: level.update(now="full")
    russia.ai.sentences, form = crowd(12)
    d = russia.make(**form)
    state = saved(d, "job.json")
    assert state["status"] == "error" and "空き" in json.dumps(state, ensure_ascii=False)
    assert len(russia.pictures.calls) < 12 and not (d / "manifest.json").exists()
    level["now"], russia.pictures.before = "ok", lambda call: None
    russia.resume(d)
    assert saved(d)["images_saved"] == 12 and len(russia.pictures.calls) == 12


def test_space_running_out_while_saving_is_told_plainly(russia, monkeypatch):
    """絵の保存だけでなく、記録を書く時に空きが無くなっても、社員に分かる文で止める。"""
    real = store.save

    def save(path, data, **kw):
        if Path(path).name == rd.PLAN:
            raise OSError(28, "No space left on device")
        return real(path, data, **kw)
    monkeypatch.setattr(store, "save", save)
    d = russia.make()
    assert saved(d, "job.json")["status"] == "error" and saved(d, "job.json")["message"] == image_errors.NO_ROOM
    assert not russia.pictures.calls


def test_a_changed_plan_is_not_drawn(russia):
    d = russia.make()
    (d / "manifest.json").unlink()
    plan = saved(d, rd.PLAN)
    for change in ({"engine": ""}, {"rows": plan["rows"][:3]}, {"options": dict(plan["options"], target_count=9)},
                   {"targets": plan["targets"][1:]}, {"targets": [*plan["targets"], dict(plan["targets"][0], index=99)]}):
        store.save(d / rd.PLAN, dict(plan, **change))
        russia.pictures.calls = []
        russia.resume(d)
        assert saved(d, "job.json")["status"] == "error" and not russia.pictures.calls


# ---- 入口と、始める前の守り ----

def test_new_russian_diagrams_are_made_here(studio):  # noqa: F811
    """2026-12-26 に切り替えた。設定のファイルの値そのものを見る（ほかの試験は、入・切を自分で決めて試す）。"""
    client = studio[0]
    assert app.get_channel("roshia")["diagram_home"] == "materials"
    assert client.get("/version").json["material_studio"]["russia_diagrams_here"] is True
    page = client.get("/materials/diagram", follow_redirects=True)
    assert page.status_code == 200 and "<iframe" not in page.text and "図解の生成を開始" in page.text
    # しばらくは並行：図解スタジオへの直接の入口を残し、1本の途中で替えないように書いておく
    assert "図解スタジオで作りかけの動画は、続きも" in page.text
    for url in ("/materials/diagram?channel=russia", "/materials?channel=russia", "/materials/guide?channel=russia"):
        assert 'href="https://zukai.apprendre.jp/"' in client.get(url).text, url
    assert "図解スタジオで作りかけの動画は" not in client.get("/materials/diagram?channel=economy").text


def test_trial_entrance_does_not_change_what_staff_see(russia):
    client = russia.client
    assert "<iframe" in client.get("/materials/diagram").text
    page = client.get("/materials/diagram?channel=russia&here=1")
    assert page.status_code == 200 and "<iframe" not in page.text and 'name="here" value="1"' in page.text
    assert "試しの入口" in page.text and "型違いの2〜3案" in page.text and 'value="mixed" data-images="3"' in page.text
    assert 'name="style_id" value="zukai_studio"' in page.text and "図解スタジオと同じ絵" in page.text
    for url in ("/materials/diagram?channel=russia", "/materials/diagram?channel=russia&style_id=zukai_studio",
                "/materials/diagram?card=AbcDE012", "/materials/diagram/history"):
        assert "<iframe" in client.get(url).text, url
    for style in (None, "zukai_studio"):
        russia.start(409, here=None, style_id=style)
    assert not russia.queue
    for url in ("/materials", "/materials?channel=russia", "/materials/guide?channel=russia", "/?channel_id=roshia"):
        assert "here=1" not in client.get(url).text


def test_a_trial_job_stays_out_of_the_lists_and_rooms_of_the_staff(switched, monkeypatch):
    """切り替える前に試しで作った回は、試しの入口の履歴にだけ並ぶ。ロシアの部屋へも知らせない。"""
    russia, client = switched, switched.client
    russia.config["diagram_home"] = "zukai"
    # スタッフが作りかけの案件（原稿待ち）のカードと、まだ案件の無いカード
    draft = store.create_project(russia.root, "russia", "スタッフの下書き", app.get_channel("roshia")["defaults"], "https://trello.com/c/AbcDE012")
    opened = {card: client.get("/materials?channel=russia&trello=https://trello.com/c/" + card) for card in ("AbcDE012", "NewCard9")}
    assert opened["AbcDE012"].location == "/?channel_id=roshia&project_id=trello-AbcDE012" and opened["NewCard9"].status_code == 200
    page = client.get("/materials/diagram?channel=russia&here=1&card=AbcDE012").text
    assert "スタッフの下書き" not in page and 'id="read-card"' in page  # カードの原稿は、試しでも読める
    d = russia.make(card="AbcDE012")
    for other in (dict(card="NewCard9", title=None), dict(project_id="trello-AbcDE012")):
        project_id = saved(russia.make(**other), "material_context.json")["project_id"]
        assert project_id.startswith("ms-") and store.get_project(russia.root, project_id)["trial"] is True
    assert store.get_project(russia.root, "trello-AbcDE012") == draft and not store.project_file(russia.root, "trello-NewCard9").exists()
    for card, answer in opened.items():
        again = client.get("/materials?channel=russia&trello=https://trello.com/c/" + card)
        assert (again.status_code, again.location) == (answer.status_code, answer.location), card
    home = client.get("/materials?channel=russia").text
    assert "スタッフの下書き" in home and '<span id="draft-count" class="count">1 件</span>' in home
    assert d.name in client.get("/materials/diagram/history?channel=russia&here=1").text
    for url in ("/materials", "/materials?channel=russia", "/?channel_id=roshia", "/materials/diagram/history?channel=russia&style_id=sozai_classic",
                "/production-history", "/production-history?channel=russia", "/compare"):
        assert d.name not in client.get(url).text, url
    assert app._notify_job_done(d.name) is False and not russia.notices
    # 番号を手で入れても、スタッフの回（文ごとに作る回）は試しの案件に入らない
    trial = saved(d, "material_context.json")["project_id"]
    assert trial not in client.get(f"/?channel_id=roshia&project_id={trial}").text
    plain = client.post("/start", headers=russia.headers, data=dict(
        channel_id="roshia", project_id=trial, manuscript_text=MANUSCRIPT, title="文ごとに作る回")).json["job_id"]
    russia.queue.clear()
    assert plain not in store.get_project(russia.root, trial)["jobs"]
    assert saved(russia.root / "output" / plain, "material_context.json") is None  # 案件を選ばずに始めた時と同じ
    # 順番待ちの一覧と、ほかの回の知らせにも、試しの回の題と名前を出さない
    monkeypatch.setattr(app, "_QUEUE", [d.name])
    (waiting,) = app.generation_board()["waiting"]
    assert (waiting["title"], waiting["creator"], waiting["trial"]) == ("試しの回", "", True)
    body = app._job_done_message("another", {"title": "別の回", "status": "completed"}, [], waiting)
    assert "試しの回" not in body and "シベリア" not in body
    monkeypatch.setattr(app, "_QUEUE", [])
    # 止まった時も、「途中で止まったままの回」には出さない
    import restart_followup
    (d / "manifest.json").unlink()
    app._set_job_state(d.name, status="error")
    monkeypatch.setitem(restart_followup._cache, "key", None)
    assert restart_followup.stopped_jobs(app) == []
    # 切り替えた後も、スタッフの履歴に混ざらない。番号で開けば、今までどおり見られる
    russia.config["diagram_home"] = "materials"
    for url in ("/materials/diagram?channel=russia", "/materials/diagram/history?channel=russia", "/materials?channel=russia"):
        assert d.name not in client.get(url).text, url
    assert d.name in client.get("/materials/diagram/history?channel=russia&here=1").text  # 試しの入口からは見つかる
    for url in (f"/materials/jobs/{d.name}", f"/progress/{d.name}", f"/production-history/{d.name}", f"/compare?jobs={d.name}"):
        page = client.get(url)
        assert page.status_code == 200 and "次の章を作る" not in page.text, url


def test_a_trial_can_go_on_to_its_next_chapter(switched):
    """試しの案件どうしは、章の続きとして作れる。切り替えた後のスタッフの回には、引き継がない。"""
    russia, client = switched, switched.client
    russia.config["diagram_home"] = "zukai"
    first = russia.make()
    project_id = saved(first, "material_context.json")["project_id"]
    link = f"/materials/diagram?channel=russia&here=1&project_id={project_id}"
    assert link.replace("&", "&amp;") in client.get("/materials/diagram/history?channel=russia&here=1").text
    page = client.get(link).text
    assert "前の章で使った指示を入れてあります" in page and f'name="project_id" value="{project_id}"' in page
    second = russia.make(**dict(chapter_two(russia), card=None, project_id=project_id))
    assert store.get_project(russia.root, project_id)["jobs"] == [first.name, second.name]
    russia.adopt(second, 1)
    assert client.get(f"/api/material-jobs/{second.name}/handoff").json["table"]["suggested"] == 6
    # 回のフォルダーが無くなっても、スタッフの「原稿を入れる案件」に出さない
    import shutil
    for d in (first, second):
        shutil.rmtree(d)
    assert "原稿を入れる案件" not in client.get("/materials?channel=russia").text
    russia.config["diagram_home"] = "materials"
    assert "原稿を入れる案件" not in client.get("/materials?channel=russia").text
    assert 'name="project_id"' not in client.get(f"/materials/diagram?channel=russia&project_id={project_id}").text
    made = saved(russia.make(here=None, project_id=project_id), "material_context.json")
    assert made["project_id"] != project_id and "trial" not in made and "trial" not in store.get_project(russia.root, made["project_id"])


@pytest.mark.parametrize("value", ["", None, "Materials", "on", 1])
def test_anything_but_the_exact_word_means_not_switched(russia, monkeypatch, value):
    set_home(monkeypatch, value)
    assert not channel_diagrams.switched(app)
    assert "<iframe" in russia.client.get("/materials/diagram").text
    assert russia.client.get("/version").json["material_studio"]["russia_diagrams_here"] is False


@pytest.fixture
def switched(russia, monkeypatch):
    russia.config = set_home(monkeypatch, "materials")
    return russia


def test_after_the_switch_every_entrance_leads_here(switched):
    client = switched.client
    assert "russia=ready" in channel_diagrams.readiness(app)
    assert client.get("/version").json["material_studio"]["russia_diagrams_here"] is True
    moved = client.get("/materials/diagram?card=AbcDE012&title=第8回")
    assert moved.status_code == 302 and moved.location == "/materials/diagram?channel=russia&card=AbcDE012&title=%E7%AC%AC8%E5%9B%9E"
    page = client.get("/materials/diagram?channel=russia")
    assert page.status_code == 200 and "試しの入口" not in page.text and "here=1" not in page.text
    for url in ("/materials/diagram?channel=russia&style_id=zukai_studio", "/materials/diagram/history?channel=russia",
                "/materials/diagram?channel=russia&style_id=sozai_classic"):
        assert client.get(url).status_code == 200, url
    # 以前の図解（図解スタジオの回）は、今までどおり枠で開ける
    for url in ("/materials/diagram/history", "/materials/diagram/jobs/20261201_120000_abcdef", "/materials/diagram?retry=20261201_120000_abcdef"):
        assert "<iframe" in client.get(url).text, url
    for url in ("/materials", "/materials?channel=russia", "/materials/guide?channel=russia"):
        text = client.get(url).text
        assert "zukai.apprendre.jp" not in text or "channel=russia" in text, url
    d = switched.make(here=None)
    assert saved(d, "job.json")["status"] == "completed" and "trial" not in saved(d, "job.json")["diagram_options"]
    for url in ("/materials/diagram/history?channel=russia", "/materials?channel=russia", "/?channel_id=roshia"):
        assert d.name in client.get(url).text, url
    assert app._notify_job_done(d.name) is None  # 試験の偽の送り口まで届いた
    (room, body, about), = switched.notices
    assert room == app.get_channel("roshia")["defaults"]["chatwork_room_id"] and about == d.name
    assert "「第7回 シベリア｜シベリア鉄道の建設」ができました" in body
    # 枠で開く以前の図解にも、新しく作る場所が分かる案内を出す
    frame = client.get("/materials/diagram/history").text
    assert 'data-new-here="1"' in frame and "この素材スタジオで作ります" in frame
    switched.config["diagram_home"] = "zukai"
    frame = client.get("/materials/diagram/history").text
    assert "data-new-here" not in frame and "図解スタジオに保存しているデータをそのまま使います。" in frame


def test_jobs_made_here_keep_working_after_switching_back(switched):
    """切り替えを戻しても、素材スタジオで作った回は、続きから作れて、直せて、書き出せる。"""
    client = switched.client
    d = switched.make(here=None, card="AbcDE012")
    (d / "manifest.json").unlink()  # 4枚目を描く前に止まった形にする
    (d / "images" / "4.png").unlink()
    switched.config["diagram_home"] = "zukai"
    assert not channel_diagrams.switched(app) and "<iframe" in client.get("/materials/diagram?channel=russia").text
    switched.pictures.calls = []
    switched.resume(d)
    assert saved(d, "job.json")["status"] == "completed" and switched.pictures.scenes() == [("4", "chart")]
    switched.adopt(d, 1, 4)
    assert switched.variant(d, "after", kind="edit", no=1, count=1, candidate_id=first_of(d, 1)["id"], instruction="矢印を太く").status_code == 200
    assert switched.export(d, table_start=11).status_code == 200
    for url in ("/materials?channel=russia", f"/materials/jobs/{d.name}", f"/progress/{d.name}", f"/production-history/{d.name}"):
        page = client.get(url)
        # 進み具合の画面の題は、開いた後に読み込む
        assert page.status_code == 200 and ("シベリア鉄道の建設" in page.text or "/progress/" in url), url
    # 戻した後の新しい回は、また図解スタジオの画面から始める
    switched.start(409, here=None, card="AbcDE012")


@pytest.mark.parametrize("channel", sorted(set(store.CHANNELS) - {"russia"}))
def test_other_channels_do_not_notice_the_switch(switched, channel):
    client, config = switched.client, switched.config
    urls = [f"/materials?channel={channel}", f"/materials/diagram?channel={channel}", f"/materials/diagram/history?channel={channel}",
            f"/materials/guide?channel={channel}", "/?channel_id=" + store.channel(channel)["source_id"]]
    after = [client.get(url) for url in urls]
    config["diagram_home"] = "zukai"
    before = [client.get(url) for url in urls]
    for url, one, two in zip(urls, before, after):
        assert (one.status_code, one.text) == (two.status_code, two.text), url


def test_missing_openai_key_is_refused_before_starting(russia, monkeypatch):
    assert "russia=ready" in channel_diagrams.readiness(app)
    monkeypatch.delenv("ROSHIA_OPENAI_API_KEY")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert "russia=setup" in channel_diagrams.readiness(app)  # 切り替える前でも、起動の記録で気づける
    assert "未接続" in russia.client.get("/materials/diagram?channel=russia&here=1").text
    russia.start(409)
    assert not russia.queue and not list((russia.root / "output").iterdir())


def test_a_missing_gemini_key_does_not_matter(russia, monkeypatch):
    monkeypatch.delenv("ROSHIA_GEMINI_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert saved(russia.make())["images_saved"] == 5


@pytest.mark.parametrize("mode,count,ok", [("single", "150", True), ("single", "151", False), ("pair", "75", True), ("pair", "76", False),
                                           ("mixed", "50", True), ("mixed", "51", False), ("other", "5", False), ("single", "0", False)])
def test_the_most_expensive_case_decides_the_limit(russia, mode, count, ok):
    russia.start(200 if ok else 409, candidate_mode=mode, target_count=count)
    assert len(russia.queue) == ok


@pytest.mark.parametrize("style", ["sozai_classic", ""])
def test_a_card_saved_with_another_style_still_makes_the_same_pictures(switched, style):
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    profile = (channel_diagrams.resolve_style(app.get_channel("roshia"), style) if style else app.get_channel("roshia")["defaults"])
    project = store.create_project(russia.root, "russia", "第7回", profile, "https://trello.com/c/AbcDE012")
    d = russia.make(card="AbcDE012")
    context = saved(d, "material_context.json")
    assert context["project_id"] == project["project_id"] == "trello-AbcDE012"
    assert context["profile"] == project["profile"]  # 案件の画風（通常モード）はそのまま
    assert context["generation_settings"]["style_preset"] == "zukai_roshia" and saved(d)["images_saved"] == 5
    assert russia.pictures.calls[0].quality == "medium"


def test_the_manuscript_of_a_new_card_is_read_by_its_number(switched, monkeypatch):
    """素材スタジオに案件がまだ無いカードでも、図解スタジオと同じように原稿を入れられる。"""
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    import cloudflare_access
    import trello_source
    asked, client = [], russia.client
    monkeypatch.setattr(cloudflare_access, "verified_email", lambda headers: "member@example.test")
    monkeypatch.setattr(trello_source, "_request", lambda channel, email, **kw: asked.append((channel, kw)) or {
        "title": "第7回", "text": MANUSCRIPT, "content_kind": "manuscript", "choices": []})
    page = client.get("/materials/diagram?channel=russia&here=1&card=AbcDE012").text
    assert 'id="read-card" data-auto="1"' in page and 'name="card" value="AbcDE012"' in page
    answer = client.get("/api/material-trello-source?channel=roshia&card=AbcDE012").json
    assert answer["ok"] and answer["text"] == MANUSCRIPT
    assert asked == [(trello_source.WORKER_CHANNELS["russia"], {"source_id": "trello:AbcDE012", "resource": ""})]
    for query in ("channel=roshia&card=..", "channel=roshia", "channel=roshia&card=AbcDE0123"):
        assert client.get("/api/material-trello-source?" + query).json["ok"] is False
    assert client.get("/api/material-trello-source?channel=unknown&card=AbcDE012").status_code == 409 and len(asked) == 1
    # 2つ目の章からは、案件のカードで読む。前の章の原稿が勝手に入らないよう、自動では読まない
    russia.make(card="AbcDE012")
    page = client.get("/materials/diagram?channel=russia&here=1&card=AbcDE012").text
    assert 'id="read-card">' in page and "data-auto" not in page
    assert "id=\"read-card\"" not in client.get("/materials/diagram?channel=russia&here=1").text


def test_a_run_can_be_made_again_from_its_manuscript_and_settings(switched):
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    client = russia.client
    d = russia.make(card="AbcDE012", candidate_mode="pair", target_count="7")
    link = f"/materials/diagram?channel=russia&from={d.name}"
    assert f'href="{link.replace("&", "&amp;")}"' in client.get(f"/progress/{d.name}").text
    page = client.get(link).text
    assert "前の回の原稿と設定を引き継ぎました" in page and SENTENCES[0][2] in page and "帝政期の服装で</textarea>" in page
    assert 'name="project_id" value="trello-AbcDE012"' in page and 'value="7" required' in page
    assert re.search(r'value="pair" data-images="2" checked', page) and "data-auto" not in page
    # 案件だけが後から削除された回でも、原稿と設定は引き継げる
    store.project_file(russia.root, "trello-AbcDE012").unlink()
    page = client.get(link).text
    assert SENTENCES[0][2] in page and 'name="project_id"' not in page and 'name="title" value="第7回 シベリア"' in page
    for wrong in ("20260101_000000_abcdef", "..", "x"):
        answer = client.get("/materials/diagram?channel=russia&here=1&from=" + wrong)
        assert answer.status_code == 409 and "前の回の原稿と設定を読めませんでした" in answer.json["error"], wrong
    # ほかのチャンネルの作る画面へは、引き継がない
    assert client.get("/materials/diagram?channel=otona&from=" + d.name).status_code == 409


def test_waiting_for_the_other_runs_is_told_before_starting(russia, monkeypatch):
    url = "/materials/diagram?channel=russia&here=1"
    assert "順番待ちに入り" not in russia.client.get(url).text
    one = dict(id="20261224_000000_abcdef", creator="", percent=0, started="", status="running", message="")
    monkeypatch.setattr(app, "generation_board", lambda: {
        "running": dict(one, title="第300回", channel="大人の学び直しTV"), "waiting": [dict(one, title="第12回", channel="日本カラクリ経済学")]})
    page = russia.client.get(url).text
    assert "いま「第300回」（大人の学び直しTV）を作っています。開始を押すと順番待ちに入り、前の2件が終わりしだい、自動で始まります。" in page


# ---- 1本を章ごとに作る時の、題・一覧・番号 ----

def chapter_two(russia):
    """同じ案件の、次の章（3か所）。"""
    russia.ai.sentences = [("illustration", "第3章 戦争", f"{n}日目の朝、兵士を乗せた列車が駅を出ました。") for n in range(1, 4)]
    russia.ai.title = "日露戦争と補給"
    return dict(manuscript_text="\n".join(text for _, _, text in russia.ai.sentences) * 2, target_count="3", card="AbcDE012")


def test_a_new_video_starts_with_the_usual_instruction(switched):
    """図解スタジオで毎回貼っていた指示は、最初から欄に入っている。前の章・前の回を引き継ぐ時は、そちらだけ。"""
    import html as escape
    russia, client = switched, switched.client
    usual, note = russia.config["diagram_instructions"], "いつもの指示を入れてあります"
    box = lambda page: escape.unescape(re.search(r'<textarea id="diagram-hint"[^>]*>(.*?)</textarea>', page, re.S)[1])  # noqa: E731
    fresh = client.get("/materials/diagram?channel=russia").text
    assert "#D9E1E8" in usual and box(fresh) == usual and note in fresh
    assert box(client.get("/materials/diagram?channel=russia&card=AbcDE012").text) == usual  # 新しい案件カードから
    for url in ("/materials/diagram?channel=russia&style_id=sozai_classic", "/materials/diagram?channel=otona"):
        other = client.get(url).text
        assert box(other) == "" and note not in other, url
    # 欄を空にして作った章の続きには、いつもの指示を足し直さない
    first = russia.make(card="AbcDE012", extra_instructions="")
    for url in ("/materials/diagram?channel=russia&project_id=trello-AbcDE012",
                f"/materials/diagram?channel=russia&from={first.name}"):
        again = client.get(url).text
        assert box(again) == "" and note not in again, url
    russia.config["diagram_instructions"] = ""  # 設定を空にすると、前と同じく空の欄から
    blank = client.get("/materials/diagram?channel=russia").text
    assert box(blank) == "" and note not in blank


def test_chapters_of_one_card_are_told_apart_and_reachable(switched):
    russia, client = switched, switched.client
    first = russia.make(card="AbcDE012")
    # 1つだけの間は、カードから開くと今までどおりその回へ進む
    assert client.get("/materials?channel=russia&trello=https://trello.com/c/AbcDE012").location == f"/materials/jobs/{first.name}"
    # そこからも、次の章を作りに行ける
    onward = 'href="/materials/diagram?channel=russia&amp;project_id=trello-AbcDE012">＋ 次の章を作る</a>'
    assert onward in client.get(f"/materials/jobs/{first.name}").text
    # 次の章の画面には、前の章の指示と候補の出し方が入っている（原稿・箇所数は引き継がない）
    blank = client.get("/materials/diagram?channel=russia&project_id=trello-AbcDE012").text
    assert "帝政期の服装で</textarea>" in blank and "前の章で使った指示を入れてあります" in blank
    assert SENTENCES[0][2] not in blank and "前の回の原稿と設定を引き継ぎました" not in blank
    fresh = client.get("/materials/diagram?channel=russia").text
    assert "帝政期の服装で" not in fresh and "同じ動画の続きの章は、" in fresh and "同じ動画の続きの章は、" not in blank
    second = russia.make(**chapter_two(russia))
    assert len(list((russia.root / "material_projects").glob("*.json"))) == 1
    opened = client.get("/materials?channel=russia&trello=https://trello.com/c/AbcDE012")
    assert opened.status_code == 302 and opened.location == "/materials?channel=russia&project=trello-AbcDE012#production-history"
    page = client.get(opened.location.split("#")[0]).text
    for text in ("シベリア鉄道の建設", "日露戦争と補給", first.name, second.name, "同じ案件で次の章を作る", "すべての制作履歴を見る"):
        assert text in page, text
    assert page.count('class="own-title"') >= 2
    assert "/materials/diagram?channel=russia&amp;project_id=trello-AbcDE012" in page
    assert "/materials/diagram/history?card=AbcDE012" in page  # 前の章を図解スタジオで作っていた時のため
    # 切り替えを戻しても、作った回は一覧に残る。次の章の入口だけが消える
    russia.config["diagram_home"] = "zukai"
    page = client.get("/materials?channel=russia&project=trello-AbcDE012").text
    assert first.name in page and second.name in page and "同じ案件で次の章を作る" not in page and "here=1" not in page
    assert "設定を直して作り直す" not in client.get(f"/progress/{first.name}").text
    assert onward not in client.get(f"/materials/jobs/{first.name}").text
    russia.config["diagram_home"] = "materials"
    assert f"/materials/diagram?channel=russia&amp;from={first.name}" in client.get(f"/progress/{first.name}").text
    library = client.get(f"/materials/jobs/{second.name}").text
    # 同じ題の札が並んでも、日時と採用の数で見分けられる（開いている回の数は、画面の上に出ている）
    russia.adopt(first, 1, 3, 5)
    revision = store.load_library(first)["revision"]  # 「素材なし」にした場面は、画面の上の数と同じく数えない
    assert russia.post(first, "selection", no=5, revision=revision, action="none").status_code == 200
    library = client.get(f"/materials/jobs/{second.name}").text
    when = r"\d{1,2}/\d{1,2} \d\d:\d\d"
    assert re.search(f'<a href="/materials/jobs/{first.name}" title="シベリア鉄道の建設"><span>シベリア鉄道の建設</span>'
                     f'<small>{when}・採用 2/4</small></a>', library)
    assert re.search(f'<a href="/materials/jobs/{second.name}" aria-current="page" title="日露戦争と補給"><span>日露戦争と補給</span>'
                     f'<small>{when}</small></a>', library)
    assert "図解スタジオと同じ絵" in library and "1回だけ描き直" not in library
    # 知らない案件・ほかのチャンネルの案件を指した時は、いつもの一覧
    for url in ("/materials?channel=russia&project=trello-Zzzzzzzz", "/materials?channel=otona&project=trello-AbcDE012"):
        assert client.get(url).status_code == 200 and "すべての制作履歴を見る" not in client.get(url).text


def test_numbers_of_the_next_chapter_continue(switched, monkeypatch):
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    # 同じ秒に作っても、作った順に続ける（番号の後ろの文字の順では、入れ替わることがある）
    ends = iter(("ffffff", "aaaaaa"))
    monkeypatch.setattr(app, "secrets", SimpleNamespace(token_hex=lambda size: next(ends)))
    first = russia.make(card="AbcDE012")
    handoff = lambda d: russia.client.get(f"/api/material-jobs/{d.name}/handoff").json["table"]  # noqa: E731
    russia.adopt(first, 1)
    assert handoff(first) == {"start": 1, "last": 5, "chosen": False, "images": 1, "suggested": 1, "why": "",
                              "archive_name": f"シベリア鉄道の建設_{first.name}_採用1枚.zip"}
    second = russia.make(**chapter_two(russia))
    russia.adopt(second, 1)
    assert handoff(second)["suggested"] == 6
    assert handoff(second)["why"] == "前の章「シベリア鉄道の建設」が 1〜5 なので、続きの番号を入れてあります。"
    assert russia.export(first, table_start=31).status_code == 200
    assert handoff(second)["suggested"] == 36 and "が 31〜35 なので" in handoff(second)["why"]  # 前の章で決めた番号の続き
    assert handoff(first)["chosen"] is True and handoff(first)["start"] == 31 and "suggested" not in handoff(first)
    assert handoff(first)["why"] == "前に書き出した時の番号を入れてあります。"
    assert russia.export(first, table_start=31).status_code == 200
    # 同じ番号で書き出し直しても、番号の記録は増えない（書き出しの記録だけ）
    assert [h["action"] for h in store.load_library(first)["history"]].count("table_start") == 1


def test_a_chapter_made_again_is_counted_once(switched):
    """同じ章を作り直しても、後ろの章の番号はずれない。作り直した回には、前に決めた番号が入る。"""
    russia = switched
    handoff = lambda d: russia.client.get(f"/api/material-jobs/{d.name}/handoff").json["table"]  # noqa: E731
    numbers = lambda *runs: [handoff(d)["suggested"] for d in runs]  # noqa: E731
    first = russia.make(card="AbcDE012")
    russia.ai.sentences = SENTENCES[:4]  # 作り直すと、場面の数が変わることがある
    again = russia.make(card="AbcDE012", target_count="4", manuscript_text=MANUSCRIPT.replace("350万人", "400万人"))
    assert numbers(first, again) == [1, 1] and handoff(again)["why"] == ""
    second = russia.make(**chapter_two(russia))
    assert numbers(second) == [5] and "が 1〜4 なので" in handoff(second)["why"]  # 新しい方の回の続き
    russia.adopt(first, 1)
    assert russia.export(first, table_start=31).status_code == 200  # 番号を決めた回があれば、そちらを使う
    assert numbers(again, second) == [31, 36]
    assert handoff(again)["why"] == "同じ原稿の別の回で決めた番号を入れてあります。"
    # 後ろの章だけを作り直しても、その章の番号は変わらない
    third = russia.make(**chapter_two(russia))
    assert numbers(third) == [36]


def test_names_in_the_archive_are_safe():
    row = {"no": "3", "keypoint": "鉄道\x07の/建設\n"}
    images = [{"asset": {"filename": f"{n}.png"}} for n in range(60)]
    assert store.name_for_table(row, images[:1], 10, 3) == "12"
    assert images[0]["table_number"] == "12" and images[0]["asset"]["archive_filename"] == "images/012_鉄道の建設.png"
    store.name_for_table(row, images, 10, 3)
    names = [image["asset"]["archive_filename"] for image in images]
    assert [image["table_number"] for image in images][:27] == ["12" + mark for mark in [*"abcdefghijklmnopqrstuvwxy", "za", "zb"]]
    assert names == sorted(names) and len(set(names)) == 60


def test_a_wrong_first_number_is_refused(russia):
    d = russia.make()
    russia.adopt(d, 1)
    for value in (0, -3, 100000, "31", 1.5, True):
        result = russia.export(d, table_start=value)
        assert result.status_code == 409 and "最初の番号" in result.json["error"], value
    assert "table_start" not in store.load_library(d)


def test_export_follows_the_numbers_of_the_directors_table(switched, tmp_path, monkeypatch):
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    d = russia.make(candidate_mode="pair", card="AbcDE012")
    russia.adopt(d, 1, 3, 4, 5)       # 場面2は採用しない＝番号を空ける
    russia.adopt(d, 4, append=True)   # 場面4は2枚
    result = russia.export(d, table_start=101)
    assert result.status_code == 200
    from urllib.parse import unquote
    assert f"シベリア鉄道の建設_{d.name}_採用5枚.zip" in unquote(result.headers["Content-Disposition"])
    with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
        names = [n for n in archive.namelist() if n.startswith("images/")]
        assert [re.fullmatch(r"images/(\d+[ab]?)_.{3,20}\.png", n).group(1) for n in names] == ["101", "103", "104a", "104b", "105"]
        assert names[0].startswith("images/101_ロシアは1891年に、")
        lib = store.load_library(d)
        for name, no, at in zip(names, ("1", "3", "4", "4", "5"), (0, 0, 0, 1, 0)):
            assert archive.read(name) == (d / lib["candidates"][no][at]["filename"]).read_bytes()
        rows = list(csv.DictReader(io.StringIO(archive.read("採用素材.csv").decode("utf-8-sig"))))
        assert [(r["章"], r["番号"], r["種類"]) for r in rows] == [
            ("第1章 鉄道の建設", "101", "図解"), ("第1章 鉄道の建設", "102", ""), ("第2章 極東へ", "103", "実写風"),
            ("第2章 極東へ", "104a", "グラフ"), ("第2章 極東へ", "104b", "グラフ"), ("第2章 極東へ", "105", "地図")]
        assert rows[-1]["クレジット"] == rd.MAP_CREDIT and {r["表示"] for r in rows} == {"素材を切り替え"}
        assert archive.read("README.txt").decode().startswith("採用した画像 5 枚（番号 101〜105）。")
        hand = json.loads(archive.read("material-handoff.json"))
        assert hand["table"]["start"] == 101 and [r["table_number"] for r in hand["rows"]] == ["101", "102", "103", "104", "105"]
        assert archive.testzip() is None and all(i.compress_type == zipfile.ZIP_STORED for i in archive.infolist())
    # コメント欄つきの一覧とスプレッドシートも、ZIP の画像と同じ番号
    numbers = ["101", "102", "103", "104a", "104b", "105"]
    listed_rows = csv.reader(io.StringIO(russia.client.get(f"/api/material-jobs/{d.name}/review.csv").data.decode("utf-8-sig")))
    assert [row[0] for row in listed_rows][1:] == numbers
    from openpyxl import load_workbook
    sheet = load_workbook(io.BytesIO(russia.client.post(f"/api/material-jobs/{d.name}/review.xlsx", headers=russia.headers).data)).active
    assert [row[0] for row in sheet.iter_rows(min_row=2, values_only=True)] == numbers
    # 倉庫（採用素材の控え）は、この ZIP を絵の印だけで組み立て直せる
    path = tmp_path / "adopted.zip"
    path.write_bytes(result.data)
    layout = material_vault.zip_map(path, hand)
    assert sum("sha" in part for part in layout["zip"]) == 5
    # 要修正メモ・コメントが結び付く番号（場面の番号）は、最初の番号を変えても変わらない
    assert [str(item["number"]) for row in store.handoff(d)["rows"] for item in store.row_images(row) if item.get("asset")] == ["1", "3", "4", "4-2", "5"]


def test_two_chapters_can_be_opened_in_the_same_folder(switched):
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    first = russia.make(card="AbcDE012")
    second = russia.make(**chapter_two(russia))
    names = []
    for d, start in ((first, 1), (second, 6)):
        russia.adopt(d, *range(1, len(saved(d)["rows"]) + 1))
        with zipfile.ZipFile(io.BytesIO(russia.export(d, table_start=start).data)) as archive:
            names += [n for n in archive.namelist() if n.startswith("images/")]
    assert len(names) == len(set(names)) == 8 and sorted(names) == names


def test_other_channels_export_as_before(russia):
    """番号の付け方・列・ZIP の名前が変わるのは、この作り方の回だけ。"""
    from test_materials import choose, make_job
    d, _, image = make_job(russia.root, name="20260801_121314_abcdef")
    choose(d, image)
    result = russia.export(d, table_start=50)
    assert result.status_code == 200 and "materials_20260801_121314_abcdef.zip" in result.headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
        assert "images/1.png" in archive.namelist()
        header = archive.read("採用素材.csv").decode("utf-8-sig").splitlines()[0]
        assert header == "章,番号,原稿,表示,採用画像,編集への指示,出典,クレジット,版,要修正メモ,コメント"
        assert "table" not in json.loads(archive.read("material-handoff.json"))
    assert "table_start" not in store.load_library(d)


def test_a_block_is_cut_between_sentences_when_the_script_has_no_line_breaks():
    said = [f"{no}番目の文は、鉄道の話を少しずつ先へ進めるための文です。" for no in range(1, 101)]
    text = "".join(said)
    first, middle, last = rd.locate(text, [said[0], said[50], said[99]])
    assert first.startswith("1番目") and last.endswith(said[99])
    for block, target in ((first, said[0]), (middle, said[50]), (last, said[99])):
        assert target in block and len(block) < 800
        assert all(part + "。" in said for part in block.split("。")[:-1]) and block.endswith("。")  # 文の途中で切れていない
    assert rd.locate("前の段落。\n" + said[0], [said[0]]) == [said[0]]  # 段落のある原稿は、段落のまま


# ---- 1枚ずつの作り直し ----

def request_of(d, request_id):
    lib = store.load_library(d)
    added = [c for found in lib["candidates"].values() for c in found if c.get("request_id") == request_id]
    return lib["requests"][request_id], lib["production_instructions"].get(request_id), added


def first_of(d, no):
    return store.load_library(d)["candidates"][str(no)][0]


def test_changing_the_type_asks_for_a_new_design(switched):
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    d = russia.make()
    russia.adopt(d)
    russia.ai.asked, russia.pictures.calls = [], []
    result = russia.variant(d, "retype-1", kind="generate", no=1, count=1, candidate_id=first_of(d, 1)["id"],
                            target_type="illustration", instruction="人物を大きく")
    assert result.status_code == 200, result.text
    (design,), (call,) = russia.ai.asked, russia.pictures.calls
    assert design.step == "設計" and SENTENCES[0][2] in design.query and SENTENCES[1][2] not in design.query
    assert "帝政期の服装で" in design.query and "人物を大きく" in design.query and design.query.count("【この1枚への指示（最優先）】") == 1
    assert (call.method, call.model, call.quality, call.size) == ("generate", "gpt-image-2.6-flare", "medium", "1536x1024")
    assert call.prompt == picture._build_full_prompt("illustration of scene 1", "illustration", ["ロシア"], False)
    request, note, (added,) = request_of(d, "retype-1")
    assert request["status"] == "completed" and request["requested_images"] == 1
    assert note["prompts"] == ["illustration of scene 1"] and note["input"] == "人物を大きく"
    assert (added["route"], added["label"], added["origin"]) == ("illustration", "イラストの別案", "ai")
    assert added["parent_id"] == first_of(d, 1)["id"]
    # 「この文は図解ではなかった」を、次の回の要所選びに渡す
    from zukai_port import type_feedback
    assert type_feedback.examples(russia.root / "output") == [
        {"sentence": SENTENCES[0][2], "given_type": "diagram", "correct_type": "illustration"}]
    russia.ai.asked = []
    russia.make()
    assert f"- 「{SENTENCES[0][2]}」は diagram ではなく illustration が合っていた" in russia.ai.asked[1].query


def test_a_trial_run_does_not_teach_the_runs_of_the_staff(russia):
    from zukai_port import type_feedback
    d = russia.make()
    russia.adopt(d)
    assert russia.variant(d, "trial-1", kind="generate", no=1, count=1, candidate_id=first_of(d, 1)["id"],
                          target_type="illustration").status_code == 200
    assert request_of(d, "trial-1")[2][0]["route"] == "illustration"
    assert type_feedback.examples(russia.root / "output") == [] and not (russia.root / "output" / "type_feedback.jsonl").exists()


def test_only_a_picture_someone_saw_teaches_the_next_run(switched):
    """描けなかった場面で種類を選んでも、「選び間違い」としては残さない（次の回の選び方を曲げないため）。"""
    russia = switched
    from zukai_port import type_feedback
    russia.pictures.fail = lambda call: "moderation_blocked" if "chart of scene 4" in call.prompt else None
    d = russia.make()
    russia.adopt(d)
    result = russia.variant(d, "no-picture", kind="generate", no=4, count=1, target_type="diagram")
    assert result.status_code == 200, result.text
    assert type_feedback.examples(russia.root / "output") == []
    assert request_of(d, "no-picture")[2][0]["route"] == "diagram"


def test_another_diagram_sees_the_earlier_designs(russia):
    d = russia.make()
    russia.adopt(d)
    for i in (1, 2):
        russia.ai.asked = []
        assert russia.variant(d, f"again-{i}", kind="generate", no=1, count=1, candidate_id=first_of(d, 1)["id"],
                              target_type="diagram").status_code == 200
        (design,) = russia.ai.asked
        assert "【図解の別案】" in design.query and design.query.count('"diagram of scene 1"') == i


def test_a_remake_is_compared_only_with_its_own_line(russia):
    """2案の回で2案目から作り直す時は、2案目とそこから作った版だけを比べる相手にする（図解スタジオと同じ）。"""
    d = russia.make(candidate_mode="pair")
    russia.adopt(d)
    a, b = sorted(store.load_library(d)["candidates"]["1"], key=lambda c: c["label"])

    def seen(name, source):
        russia.ai.asked = []
        answer = russia.variant(d, name, kind="generate", no=1, count=1, candidate_id=source["id"], target_type="diagram")
        assert answer.status_code == 200, answer.text
        (design,) = russia.ai.asked
        return re.findall(r'"(diagram of scene 1[^"]*)"', design.query)
    assert seen("from-b", b) == ["diagram of scene 1 view b"]
    child = request_of(d, "from-b")[2][0]
    assert seen("from-child", child) == ["diagram of scene 1 view b", "diagram of scene 1"]
    assert seen("from-a", a) == ["diagram of scene 1 view a"]


def test_a_remake_keeps_the_words_and_the_chapter_of_the_first_design(russia, monkeypatch):
    """入れる語を選べなかった要所では、設計の AI が補った語を使い続ける。空の章に「原稿」を足さない。"""
    points, design = russia.ai.answer_points, russia.ai.design
    monkeypatch.setattr(russia.ai, "answer_points", lambda query: [
        dict(p, allowed_terms=[], section="") if p["index"] == 1 else p for p in points(query)])
    monkeypatch.setattr(russia.ai, "design", lambda item, mixed, pair: dict(design(item, mixed, pair), used_labels=["1891年", "原稿に無い語"]))
    d = russia.make()
    row = saved(d)["rows"][0]
    assert (row["allowed_terms"], row["chapter_title"]) == ([], "原稿")
    russia.adopt(d)
    russia.ai.asked, russia.pictures.calls = [], []
    assert russia.variant(d, "words", kind="generate", no=1, count=1, candidate_id=first_of(d, 1)["id"],
                          target_type="illustration").status_code == 200
    (design_call,), (call,) = russia.ai.asked, russia.pictures.calls
    item = json.loads(design_call.query[design_call.query.index("視覚化ポイント:\n") + 9:design_call.query.index("\n]\n") + 2])[0]
    assert (item["allowed_terms"], item.get("section") or "") == (["1891年"], "")
    assert call.prompt == picture._build_full_prompt("illustration of scene 1", "illustration", ["1891年"], False)


def test_a_missing_second_candidate_is_told(russia):
    """「2案を比較する」で1案だけ描けた時。できた案は足し、足りないことと理由を画面へ渡す。"""
    d = russia.make()
    russia.adopt(d)
    for name, body in (("make", dict(kind="generate")), ("mend", dict(kind="edit", candidate_id=first_of(d, 2)["id"], instruction="人物を大きく"))):
        errors = iter([None, "moderation_blocked"])
        russia.pictures.fail = lambda call: next(errors)
        assert russia.variant(d, name, no=2, count=2, **body).status_code == 200
        request, _, added = request_of(d, name)
        assert request["status"] == "completed" and len(added) == request["created_images"] == 1
        assert request["shortfall"] == "1案は描けませんでした。" + image_errors.plain("moderation_blocked")
    russia.pictures.fail = lambda call: None
    assert russia.variant(d, "both", kind="generate", no=2, count=2).status_code == 200
    assert "shortfall" not in request_of(d, "both")[0] and len(request_of(d, "both")[2]) == 2


def test_two_more_candidates_differ(russia):
    d = russia.make()
    russia.adopt(d)
    russia.ai.asked, russia.pictures.calls = [], []
    assert russia.variant(d, "two-more", kind="generate", no=2, count=2).status_code == 200
    first, second = russia.ai.asked
    assert "【もう1案】" not in first.query and "【もう1案】" in second.query
    request, note, added = request_of(d, "two-more")
    assert len(added) == len(russia.pictures.calls) == len(note["prompts"]) == 2 and request["requested_images"] == 2
    assert {c["label"] for c in added} == {"追加の候補"} and {c["route"] for c in added} == {"illustration"}


def test_more_of_a_chart_stays_a_chart(russia):
    d = russia.make()
    russia.adopt(d)
    russia.pictures.calls = []
    assert russia.variant(d, "more", kind="generate", no=4, count=1).status_code == 200
    request, note, (added,) = request_of(d, "more")
    assert (added["route"], added["label"]) == ("chart", "追加の候補") and len(russia.pictures.calls) == request["requested_images"] == 1


def test_another_map_costs_nothing_and_says_when_it_is_the_same(russia):
    d = russia.make()
    russia.adopt(d)
    russia.pictures.calls = []
    # 同じ地図になった時は「候補を追加しました」と言わず、変え方を伝える
    same = russia.variant(d, "same", kind="generate", no=5, count=1)
    assert same.status_code == 409 and "まったく同じ地図" in same.json["error"] and "どんな案にするか" in same.json["error"]
    assert request_of(d, "same")[0]["status"] == "failed" and len(store.load_library(d)["candidates"]["5"]) == 1
    russia.ai.map = dict(MAP_SPEC, highlight=[{"a3": "RUS", "tone": "accent"}], arrows=[])
    russia.ai.asked = []
    result = russia.variant(d, "other", kind="generate", no=5, count=1, instruction="矢印は無しで")
    assert result.status_code == 200, result.text
    assert "矢印は無しで" in russia.ai.asked[0].query and SENTENCES[4][2] in russia.ai.asked[0].query
    request, note, (added,) = request_of(d, "other")
    assert (added["route"], added["origin"], added["attribution"]) == ("map", "data_map", rd.MAP_CREDIT)
    assert not russia.pictures.calls and request["requested_images"] == 0


def test_the_screen_knows_what_to_make_instead_of_a_map(russia):
    """地図をやめる時に、要所を選んだ AI が決めた代わりの種類を「おすすめ」として出す。"""
    rows = russia.client.get(f"/api/material-jobs/{russia.make().name}").json["rows"]
    assert [row.get("map_alt") for row in rows] == [None] * 4 + ["realphoto"]


def test_a_map_that_cannot_be_drawn_does_not_become_a_paid_picture(russia, monkeypatch):
    d = russia.make()
    russia.adopt(d)
    russia.pictures.calls = []
    monkeypatch.setattr(rd, "render_map_file", lambda *a, **kw: (False, "地図を描けませんでした", []))
    result = russia.variant(d, "no-map", kind="generate", no=1, count=1, candidate_id=first_of(d, 1)["id"], target_type="map")
    assert result.status_code == 409 and not russia.pictures.calls and request_of(d, "no-map")[0]["status"] == "failed"


def test_edits_keep_the_size_and_use_the_editing_model(russia):
    d = russia.make()
    russia.adopt(d)
    picked = first_of(d, 1)
    for i in range(1, 4):
        russia.pictures.calls = []
        result = russia.variant(d, f"edit-{i}", kind="edit", no=1, count=1, candidate_id=picked["id"], instruction="矢印を太く")
        assert result.status_code == 200, result.text
        (call,) = russia.pictures.calls
        assert (call.method, call.model, call.quality, call.size) == ("edit", rd.EDIT_MODEL, "medium", "1536x1024")
        assert call.prompt == "矢印を太く" + rd.edit_prompts.INSTRUCT_SUFFIX
        name, data, mime = call.image
        with Image.open(io.BytesIO(data)) as sent:
            assert sent.size == (1536, 1024) and mime == "image/png"
        _, note, (added,) = request_of(d, f"edit-{i}")
        assert added["route"] == "diagram" and added["label"] == "手直し案" and note["prompts"] == [call.prompt]
        with Image.open(d / picked["filename"]) as before, Image.open(d / added["filename"]) as after:
            assert before.size == after.size
        picked = added
    # 「最初の版から、まとめて直す」は、最初の絵に3回分の指示を一度に入れる
    russia.pictures.calls = []
    assert russia.variant(d, "from-first", kind="edit", no=1, count=1, candidate_id=picked["id"], instruction="色を薄く",
                          edit_base="first").status_code == 200
    (call,) = russia.pictures.calls
    assert call.prompt.count("矢印を太く") == 3 and "4. 色を薄く" in call.prompt


def test_buttons_send_the_words_of_the_diagram_studio(russia):
    d = russia.make()
    russia.adopt(d)
    for preset, text in (("remove_text", rd.edit_prompts.REMOVE_TEXT_PROMPT), ("add_icons", rd.edit_prompts.ADD_ICONS_PROMPT)):
        russia.pictures.calls = []
        assert russia.variant(d, preset, kind="edit", no=1, count=1, candidate_id=first_of(d, 1)["id"], preset=preset).status_code == 200
        assert [call.prompt for call in russia.pictures.calls] == [text]
        assert request_of(d, preset)[2][0]["label"] == russia_materials.EDIT_PRESETS[preset][0]


def test_a_scene_that_was_not_drawn_can_be_made_later(russia):
    russia.pictures.fail = lambda call: "moderation_blocked" if "scene 4" in call.prompt else None
    d = russia.make()
    russia.adopt(d)
    assert not store.load_library(d)["candidates"].get("4")
    russia.pictures.fail = lambda call: None
    assert russia.variant(d, "later", kind="generate", no=4, count=1).status_code == 200
    assert request_of(d, "later")[2][0]["route"] == "chart"


@pytest.mark.parametrize("error,words", [
    ("Your request was rejected by the safety system. moderation_blocked", "安全"), ("Request timed out.", ""), ("insufficient_quota", "")])
def test_failed_candidates_say_why_and_charge_once_for_lasting_reasons(russia, error, words):
    d = russia.make()
    russia.adopt(d)
    before = store.load_library(d)["candidates"]
    for i, body in enumerate((dict(kind="edit", instruction="矢印を太く"), dict(kind="generate", target_type="illustration"))):
        russia.pictures.calls, russia.pictures.fail = [], lambda call: error
        result = russia.variant(d, f"broken-{i}", no=1, count=1, candidate_id=first_of(d, 1)["id"], **body)
        assert result.status_code in (400, 409, 502, 503), result.status_code
        assert result.json["error"] == image_errors.plain(error) + "元の画像と採用は、そのままです。" and words in result.json["error"]
        assert len(russia.pictures.calls) == (1 if image_errors.lasting(error) else rd.ATTEMPTS)
        assert request_of(d, f"broken-{i}")[0]["status"] == "failed"
    assert store.load_library(d)["candidates"] == before
    # 失敗した後も、同じ場面でもう一度頼める
    russia.pictures.fail = lambda call: None
    assert russia.variant(d, "works", kind="edit", no=1, count=1, candidate_id=first_of(d, 1)["id"], instruction="矢印を太く").status_code == 200


def test_a_silent_ai_does_not_buy_a_picture_for_one_scene(russia):
    d = russia.make()
    russia.adopt(d)
    russia.pictures.calls, russia.ai.down = [], {"設計"}
    result = russia.variant(d, "silent", kind="generate", no=1, count=1, candidate_id=first_of(d, 1)["id"], target_type="illustration")
    assert result.status_code != 200 and "もう一度お試しください" in result.json["error"] and not russia.pictures.calls


def test_full_storage_while_making_one_candidate(russia):
    d = russia.make()
    russia.adopt(d)
    russia.pictures.before = lambda call: (_ for _ in ()).throw(OSError(28, "No space left on device"))
    result = russia.variant(d, "no-room", kind="edit", no=1, count=1, candidate_id=first_of(d, 1)["id"], instruction="矢印を太く")
    assert result.status_code == 507 or "空き" in result.json["error"]
    assert STORAGE_FULL and request_of(d, "no-room")[0]["status"] == "failed"


def test_marked_parts_keep_the_way_of_this_studio_without_its_background_rules(russia, monkeypatch):
    d = russia.make()
    russia.adopt(d)
    seen, russia.pictures.calls = [], []

    def generation(**kw):
        seen.append(kw)
        Image.new("RGB", (1536, 864), "navy").save(kw["output_dir"] / "1.png")
        return [{"index": 1, "success": True, "filename": "1.png"}]
    monkeypatch.setattr("generator.run_parallel_generation", generation)
    result = russia.variant(d, "part", kind="edit", no=1, count=1, candidate_id=first_of(d, 1)["id"], instruction="ここだけ赤く",
                            edit_scope="regions", regions=json.dumps([[[100, 200], [300, 200], [300, 500], [100, 500]]]))
    assert result.status_code == 200, result.text
    assert seen[0]["channel_id"] == "" and not russia.pictures.calls and request_of(d, "part")[2][0]["label"] == "部分修正案"


def test_progress_screen_cannot_break_a_diagram_job(russia):
    d = russia.make()
    before = {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
    for body in ({}, {"force_route": "illustration"}, {"force_route": "skip"}, {"diagram_edit": "1", "diagram_labels": "鉄道"}):
        result = russia.client.post(f"/api/regenerate/{d.name}/1", headers=russia.headers, data=body)
        assert result.status_code == 409 and "候補を比較・採用する" in result.json["error"], body
    assert {p: p.read_bytes() for p in d.rglob("*") if p.is_file()} == before
    assert 'data-diagram-mode="zukai"' in russia.client.get(f"/progress/{d.name}").text


# ---- 公開後の片付けと控え ----

def test_chapters_are_cleaned_thirty_days_after_the_release(switched, monkeypatch):
    """1本の動画を章ごとに作った回が、全部その動画の回と分かり、30日後に絵だけ消える。原稿・指示・採用の記録は残る。"""
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    import production_history as history
    import release_match as rules
    from test_release_cleanup import DAY, KEY, NOW, VIDEO, age, clean, look
    import release_cleanup
    import threading
    monkeypatch.setattr(rules, "PUBLIC", KEY.public_key().public_bytes_raw().hex())
    monkeypatch.setattr(app, "_deploy_guard", SimpleNamespace(lock=threading.RLock(), intake_open=lambda: True, _busy=lambda: False),
                        raising=False)
    entry = release_cleanup.ReleaseCleanup(lambda environ, start: [b""], app, lambda: False)
    spoken, jobs = "", []
    for chapter in range(3):
        russia.ai.sentences = [("illustration", f"第{chapter + 1}章", f"{chapter * 100 + n * 7}年の冬、{n * 13}本の列車が第{chapter + 1}の港へ"
                                f"{n * 31 + chapter}トンの石炭を届けました。") for n in range(1, 13)]
        text = "\n".join(t for _, _, t in russia.ai.sentences)
        spoken += text
        d = russia.make(manuscript_text=text, target_count="12", card="AbcDE012")
        russia.adopt(d, 1)
        old = d.with_name(f"20261001_12000{chapter}_abcde{chapter}")  # 作った日を、公開より前にする
        d.rename(old)
        context = saved(old, "material_context.json")
        store.save(old / "material_context.json", dict(context, job_id=old.name))
        jobs.append(old)
    monkeypatch.setattr(history, "retired", history.retired)
    now = NOW

    def listed(days):
        return [{"id": VIDEO, "channel": "russia", "published": now - int(days * DAY), "marks": rules.pack(rules.marks(rules.plain(spoken)))}]
    for d in jobs:
        age(d, 45)
    assert {look(entry, listed(29))[d.name]["state"] for d in jobs} == {"waiting"}
    rows = look(entry, listed(40))
    assert {rows[d.name]["state"] for d in jobs} == {"due"}, rows
    texts = {p: p.read_bytes() for d in jobs for p in d.rglob("*") if p.suffix in (".json", ".txt")}
    done = clean(entry, listed(40), {d.name: VIDEO for d in jobs})
    assert {done[d.name]["state"] for d in jobs} == {"cleaned"}
    assert not [p for d in jobs for p in d.rglob("*.png")]
    assert all(p.read_bytes() == raw for p, raw in texts.items())
    page = russia.client.get("/production-history/" + jobs[0].name).text
    assert "シベリア鉄道の建設" in page and "illustration of scene 1" in page


def test_the_vault_copy_can_be_rebuilt(switched, tmp_path):
    russia = switched  # 切り替えた後のスタッフの使い方（試しの回は、カードに結び付けない）
    d = russia.make(card="AbcDE012")
    russia.adopt(d, *range(1, 6))
    data = russia.export(d, table_start=7).data
    path = tmp_path / "x.zip"
    path.write_bytes(data)
    hand = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("material-handoff.json"))
    layout = material_vault.zip_map(path, hand)
    assets = {c["sha256"]: d / c["filename"] for found in store.load_library(d)["candidates"].values() for c in found}
    again = b"".join(base64.b64decode(part["raw"]) if "raw" in part else assets[part["sha"]].read_bytes() for part in layout["zip"])
    assert again == data
    assert store.handoff(d)["selection_hash"] == hand["selection_hash"]
    names = [name for name, _ in material_vault.files(d)]
    assert "job/" + rd.PLAN in names and "job/" + rd.POINTS in names  # 要所と設計も控えに入る
