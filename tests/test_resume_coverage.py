"""Offline regression for interrupted material runs and explicit scene budgets."""
import hashlib
import io
import json
from pathlib import Path
import sys

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline
from test_scene_plan import make_pipeline, row


def test_resume_preserves_nine_and_requests_only_missing_or_incomplete(tmp_path, monkeypatch):
    images = tmp_path / "images"
    images.mkdir()
    script = ("てすとです。\r\n" * 31).encode()
    (tmp_path / "manuscript.txt").write_bytes(script)
    # A gap in the numbering is intentional. Scene numbers must survive the restart.
    numbers = [*range(1, 31), 35]
    rows = [{"no": n, "sentence": f"{n}番目のテスト文章です。", "chapter_title": "第1章",
             "block_text": ""} for n in numbers]
    for name, obj in {
        "split_result": {"analysis": {"title": "検証"}, "chapters": [{"title": "第1章", "blocks": []}],
                         "rows": rows, "total_sentences": len(rows)},
        "routes": {str(n): {"route": "illustration", "reason": "r"} for n in numbers},
        "prompts": {"rows": [{**r, "prompt": "an illustration", "type": "illustration", "allowed_terms": []}
                             for r in rows]},
    }.items():
        (tmp_path / (name + ".json")).write_text(json.dumps(obj), "utf-8")

    def sample(color):
        buf = io.BytesIO()
        with Image.new("RGB", (96, 54), color) as im:
            im.save(buf, "PNG")
        return buf.getvalue()

    good = sample("white")
    for n in numbers[:9]:
        (images / f"{n}.png").write_bytes(good)
    broken = {23: good[:22], 35: good[:40]}
    for n, data in broken.items():
        (images / f"{n}.png").write_bytes(data)
    asked = []

    def generate(**kw):
        for prompt in kw["prompts"]:
            no = prompt["index"]
            assert no not in asked and no not in numbers[:9]
            asked.append(no)
            (images / f"{no}.png").write_bytes(sample("gray"))
        return [{"index": n, "filename": f"{n}.png", "success": True,
                 "type": "illustration", "prompt": "an illustration", "error": ""} for n in asked]

    def unexpected(*a, **k):
        pytest.fail("The saved plan should not be generated again")

    for step in ("split_manuscript", "route_all_sentences", "generate_all_prompts"):
        monkeypatch.setattr(pipeline, step, unexpected)
    monkeypatch.setattr(pipeline, "get_anthropic_client", lambda *a, **kw: object())
    monkeypatch.setattr(pipeline, "run_parallel_generation", generate)
    manifest = pipeline.SentencePipeline(
        script.decode(), tmp_path, provider="nanobanana", gemini_key="dummy", verify_diagrams=False,
        web_image_count=0, route_mode="auto", resume=True, beat_mode=False, coverage_mode="scene").run()
    assert sorted(asked) == numbers[9:] and manifest["generated"] == 31
    assert (tmp_path / "manuscript.txt").read_bytes() == script
    assert all((images / f"{n}.png").read_bytes() == good for n in numbers[:9])
    for n, data in broken.items():
        copy = tmp_path / "images_recovery_originals" / f"{n}.{hashlib.sha256(data).hexdigest()}.png"
        assert copy.read_bytes() == data
    assert all((images / f"{n}.png").read_bytes() == sample("gray") for n in asked)


@pytest.mark.parametrize("count,expected", [(265, 265), (315, 300)])
def test_scene_budget_does_not_invent_or_repeat_scenes(tmp_path, count, expected):
    source = [row(n, "検査する文です。") for n in range(1, count + 1)]
    source.append(row(count + 1, "では、始めましょう。", route="skip"))
    routes = {r["no"]: {"route": r["route"], "importance": 2} for r in source}
    alloc = {n: {"display": "image" if n <= 141 else "none", "importance": 2} for n in routes}
    plan = make_pipeline(tmp_path, max_diagrams=300)
    assert plan._fill_scenes(source, routes, alloc) == expected - 141
    assert plan._fill_scenes(source, routes, alloc) == 0
    assert sum(a["display"] == "image" for a in alloc.values()) == expected
    assert all(alloc[n]["display"] == "image" for n in range(1, 142))
    assert alloc[count + 1]["display"] != "image"
