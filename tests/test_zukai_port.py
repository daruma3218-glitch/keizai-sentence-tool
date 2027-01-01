"""図解スタジオの部品の写し（zukai_port/）と、素材スタジオとの橋渡し。

- 写しは図解スタジオの原本と一字一句同じ（隣に zukai-tool がある時だけ照合。無い時も、手で書き換えたら指紋で分かる）
- AI の頼み方（モデル・考える量・待つ時間）は図解スタジオと同じで、契約枠の CLI だけを通る
- 素材スタジオの設定（PROMPTER_MODEL など）に引きずられない
- 「生成を止める」は、写した部品の途中でも「中止」として伝わる
"""
import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import copy_zukai  # noqa: E402
import job_control  # noqa: E402
import subscription_runtime  # noqa: E402
from zukai_port import bridge, candidates, edit_prompts, extractor, picture, prompter, retype, type_feedback  # noqa: E402

ZUKAI = ROOT.parent / "zukai-tool"
beside = pytest.mark.skipif(not (ZUKAI / "extractor.py").exists(), reason="zukai-tool が隣にない（本番の検査では照合しない）")


@beside
def test_every_copy_matches_the_original_studio():
    for name, text in copy_zukai.build().items():
        assert (copy_zukai.PORT / name).read_text(encoding="utf-8") == text, name


@beside
def test_copy_stops_when_the_original_changes_under_the_table(tmp_path):
    for name in ("extractor.py", "prompter.py", "candidates.py", "type_feedback.py", "generator.py", "retype.py", "image_edit.py"):
        (tmp_path / name).write_bytes((ZUKAI / name).read_bytes())
    assert copy_zukai.build(tmp_path) == copy_zukai.build()
    text = (tmp_path / "extractor.py").read_text(encoding="utf-8")
    (tmp_path / "extractor.py").write_text(text.replace("import type_feedback\n", "import type_feedback as tf\n"), encoding="utf-8")
    with pytest.raises(SystemExit):
        copy_zukai.build(tmp_path)


def test_copies_were_not_changed_by_hand():
    """隣に zukai-tool が無い所（GitHub・本番のビルド）でも、写しだけを直した時に止まる。"""
    marks = json.loads(copy_zukai.FINGERPRINTS.read_text(encoding="utf-8"))
    copied = {source_target[1] for source_target in (*copy_zukai.WHOLE, *copy_zukai.PARTS)}
    assert set(marks) == copied and copied | {"__init__.py", "bridge.py"} == {p.name for p in copy_zukai.PORT.glob("*.py")}
    for name, mark in marks.items():
        text = (copy_zukai.PORT / name).read_text(encoding="utf-8")
        assert copy_zukai.fingerprint(text) == mark == copy_zukai.fingerprint(text.replace("\n", "\r\n")), name


def ask(monkeypatch, answer="[]"):
    asked = []

    def generate(system, query, **options):
        asked.append({"system": system, "query": query, **options})
        return (answer(query) if callable(answer) else answer), {}
    monkeypatch.setattr(subscription_runtime, "generate", generate)
    return asked


def test_ai_is_asked_the_same_way_as_the_original_studio(monkeypatch):
    asked = ask(monkeypatch, "ok")
    assert bridge.claude_query(None, "本文", "決まり", max_tokens=16000, model="gpt-6-astra", workload="diagram_selection") == "ok"
    (call,) = asked
    assert call["system"] == "決まり" and call["query"] == "本文"
    assert call["workload"] == "diagram_selection" and call["effort"] == "high"
    assert call["model"] == "gpt-6-astra" and call["max_tokens"] == 16000 and call["timeout"] == 900
    # 記録は素材スタジオのロシアの分として残す
    assert call["tool"] == "sentence" and call["channel"] == "roshia"
    # 両方の契約枠が使えない時の動き（待つ・知らせる）は図解スタジオと同じ＝既定のまま。従量の API の経路は無い
    assert "allow_fallback" not in call and "notify" not in call


@pytest.mark.parametrize("setting", ["PROMPTER_MODEL", "EXTRACTOR_MODEL", "ROUTER_MODEL"])
def test_settings_of_this_studio_do_not_change_the_copied_ai(monkeypatch, setting):
    monkeypatch.setenv(setting, "claude-opus-5-6")
    try:
        for part in (prompter, extractor):
            module = importlib.reload(part)
            assert "astra" in module.CLAUDE_MODEL, (part.__name__, module.CLAUDE_MODEL)
    finally:
        monkeypatch.undo()
        for part in (prompter, extractor):
            importlib.reload(part)


def test_stop_button_reaches_the_copied_parts_as_a_stop(tmp_path):
    check = bridge.stop_when(tmp_path)
    check()
    job_control.request(tmp_path)
    try:
        with pytest.raises(bridge.JobCancelled) as stopped:
            check()
    finally:
        job_control.clear(tmp_path)
    # 回の流れ（app）には「中止」、AI を呼ぶ部品には「失敗ではない」と伝わる
    assert isinstance(stopped.value, job_control.JobCancelled)
    assert isinstance(stopped.value, subscription_runtime.RequestCancelled)


def test_stop_in_the_middle_of_the_design_is_not_replaced_by_a_simple_prompt(monkeypatch, tmp_path):
    def generate(*args, cancel_check=None, **kwargs):
        cancel_check()
        raise AssertionError("止めた後に AI を呼んだ")
    monkeypatch.setattr(subscription_runtime, "generate", generate)
    job_control.request(tmp_path)
    try:
        with pytest.raises(job_control.JobCancelled):
            prompter.generate_all_prompts(None, [{"index": 1, "excerpt": "抜粋", "type": "diagram"}], "題",
                                          cancel_check=bridge.stop_when(tmp_path))
    finally:
        job_control.clear(tmp_path)


def test_points_carry_their_words_and_section(monkeypatch):
    points = [{"index": n, "excerpt": f"{n}番目の文。キーウに着く。", "section": "第1章", "type": kind, "keypoint": "キーウに着く",
               "allowed_terms": ["キーウ", "原稿に無い地名"]} for n, kind in enumerate(("diagram", "chart", "realphoto", "illustration", "map"), 1)]
    ask(monkeypatch, json.dumps(points, ensure_ascii=False))
    got = extractor.extract_visual_points(None, "原稿" * 100, {"title": "題", "sections": [], "keywords": []}, target_count=5)
    assert [p["type"] for p in got] == ["diagram", "chart", "realphoto", "illustration", "map"]
    # 画像に入れてよい語は、抜粋にある語だけが残る
    assert all(p["allowed_terms"] == ["キーウ"] and p["section"] == "第1章" for p in got)


def test_expand_counts_like_the_original_studio():
    def spread(mode, **more):
        prompts = [{"index": 1, "type": "diagram", "prompt": "a", "variants": [
                        {"variant": "a", "type": "diagram", "prompt": "a"}, {"variant": "b", "type": "illustration", "prompt": "b"},
                        {"variant": "c", "type": "illustration", "prompt": "同じ種類の案は1つ"}, {"variant": "d", "type": "realphoto", "prompt": "d"},
                        {"variant": "e", "type": "chart", "prompt": "4つ目は入れない"}], **more},
                   {"index": 2, "type": "map", "prompt": "m", "map_spec": {"places": []}},
                   {"index": 3, "type": "chart", "prompt": "c"}]
        entries = candidates.expand(prompts, mode, "data", map_enabled=True)
        assert [e["index"] for e in entries] == list(range(1, len(entries) + 1))
        assert [e.get("render") for e in entries if e["group"] == 2] == ["map"]  # 実データの地図は、いつも1案
        return [(e["group"], e["variant"], e["type"], e["prompt"]) for e in entries if e["group"] != 2]
    assert spread("single") == [(1, "", "diagram", "a"), (3, "", "chart", "c")]
    # 構図違いの2案は、2つ目の指示だけを使い、種類は変えない。2つ目が無い時は同じ指示で2枚
    assert spread("pair") == [(1, "a", "diagram", "a"), (1, "b", "diagram", "b"), (3, "a", "chart", "c"), (3, "b", "chart", "c")]
    # 型違いは、違う種類だけを3案まで
    assert spread("mixed") == [(1, "a", "diagram", "a"), (1, "b", "illustration", "b"), (1, "c", "realphoto", "d"), (3, "", "chart", "c")]
    assert spread("mixed", variants=None) == [(1, "", "diagram", "a"), (3, "", "chart", "c")]


def test_design_of_another_type_keeps_the_excerpt_and_words(monkeypatch):
    monkeypatch.setenv("ZUKAI_ROSHIA_FIRST", "off")  # 前の形の答えで確かめる。新しい設計は test_russia_first_picture.py
    seen = ask(monkeypatch, json.dumps([{"index": 1, "prompt": "A new illustration"}]))
    item = {"index": 7, "type": "diagram", "excerpt": "抜粋の文。", "section": "第2章", "keypoint": "要点", "allowed_terms": ["ロシア"],
            "prompt": "old diagram"}
    settings = {"title": "題", "user_instructions": "", "worldview_preset": "roshia", "no_text_mode": False}
    entry = retype.design(item, "illustration", settings, "8.png", client=object())
    assert entry["type"] == "illustration" and entry["prompt"] == "A new illustration" and entry["filename"] == "8.png"
    assert entry["excerpt"] == "抜粋の文。" and entry["allowed_terms"] == ["ロシア"]
    assert "抜粋の文。" in seen[0]["query"]


def test_edit_words_and_picture_words_are_present():
    assert edit_prompts.INSTRUCT_SUFFIX.strip().startswith("Only change what is requested above.")
    assert picture.PHOTO_SIZE == "1536x864"
    text = picture._build_full_prompt("scene", "diagram", ["ロシア"])
    assert "scene" in text and "ロシア" in text
    assert "ロシア" not in picture._build_full_prompt("scene", "diagram", ["ロシア"], no_text=True)


def test_type_examples_are_kept_beside_the_jobs(tmp_path):
    type_feedback.record(tmp_path, "抜粋の文。", "diagram", "illustration", "job1")
    block = type_feedback.prompt_block(type_feedback.examples(tmp_path))
    assert "抜粋の文。" in block and "diagram" in block and "illustration" in block
    assert type_feedback.prompt_block(type_feedback.examples(tmp_path / "none")) == ""
