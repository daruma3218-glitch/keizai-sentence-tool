"""強調の線（黄色の「ちょんちょん」）は1枚に1か所まで（2026-12-22 カラクリの Sayumi さん）。

指示文で頼んでいないのに、画像AIが見出し・先生の頭・看板・建物の横へ線を足し、手直しでは元画像の線を
まねて新しい要素にも増やしていた（「消費税２」№137）。

- 新しく描く時: 最も大事な1か所だけ。無ければ入れない
- 手直し: 新しく足さない（依頼した時は足す・消す）
- 数字カードの描き直しも同じ
- 案件は作成時の世界観を保存しているので、文は設定ファイルでなく生成側で足す（作成済みの回にも効く）
- ほかのチャンネルの指示は変えない
"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import chart_restyle
import generator

ROOT = Path(__file__).resolve().parents[1]
CHANNELS = {c["id"]: c for c in json.loads((ROOT / "channels.json").read_text(encoding="utf-8"))["channels"]}
WORLD = CHANNELS["keizai"]["defaults"]["worldview_desc"]
NEW, EDIT = generator._ACCENT_MARKS_RULE, generator._ACCENT_MARKS_EDIT_RULE


@pytest.mark.parametrize("kind", generator.STYLE_LOCK_TYPES)
def test_new_images_of_a_saved_project_get_the_rule_once(kind):
    assert "ACCENT MARKS" not in WORLD  # 保存済みの世界観に無くても効く
    prompt = generator._build_full_prompt("A price tag.", kind, style_lock=WORLD)
    assert prompt.count(NEW) == 1 and EDIT not in prompt
    assert prompt.index("A price tag.") < prompt.index(NEW)  # 場面の文の後ろ＝場面側の「きらめき」より優先


@pytest.mark.parametrize("channel_id", [c for c in CHANNELS if c != "keizai"])
def test_other_channels_keep_their_prompts(channel_id):
    channel = CHANNELS[channel_id]
    worlds = [channel["defaults"].get("worldview_desc", "")] + [
        s["overrides"].get("worldview_desc", "") for s in channel.get("styles", [])]
    for world in worlds:
        assert not generator.limits_accent_marks(world)
        for lock in ("", world):
            assert "ACCENT MARKS" not in generator._build_full_prompt("A price tag.", "diagram", style_lock=lock)


def _edit(tmp_path, monkeypatch, world, reference=None, ask="先生を左に足して"):
    source = tmp_path / "source.png"
    Image.new("RGB", (32, 18), (177, 214, 238)).save(source)
    gen = generator.ParallelImageGenerator(
        provider=generator.PROVIDER_GPT_IMAGE, openai_api_key="test-only", concurrency=1,
        reference_image_path=reference, edit_image_path=str(source), style_lock_text=world)
    seen = []

    def dispatch(prompt, path, *args):
        seen.append(prompt)
        Image.new("RGB", (32, 18), "white").save(path)
        return True, ""

    monkeypatch.setattr(gen, "_dispatch_sync_generate", dispatch)
    entry = {"index": 1, "prompt": "x", "type": "diagram", "edit_source": True,
             "edit_mode": "instruction_only", "edit_instruction": ask}
    assert asyncio.run(gen.generate_all([entry], tmp_path / "out"))[0]["success"]
    return seen[0]


@pytest.mark.parametrize("reference", [None, str(ROOT / "references" / "keizai_professor.png")])
def test_edit_does_not_multiply_the_marks(tmp_path, monkeypatch, reference):
    # 一般の人物・図の手直しは先生の見本を渡さない。見本の有無に関わらず足す
    prompt = _edit(tmp_path, monkeypatch, WORLD, reference)
    assert prompt.count(EDIT) == 1 and NEW not in prompt
    assert generator.instruction_edit_prompt("先生を左に足して") in prompt


def test_edit_in_other_channels_is_unchanged(tmp_path, monkeypatch):
    assert "ACCENT MARKS" not in _edit(tmp_path, monkeypatch, "")


@pytest.mark.parametrize("world, expected", [(WORLD, 1), ("CHANNEL WORLD", 0)])
def test_number_card_redraw_follows_the_same_rule(tmp_path, world, expected):
    chart = tmp_path / "chart.png"
    Image.new("RGB", (32, 18), "white").save(chart)
    seen = []

    class Images:
        def edit(self, **kwargs):
            seen.append(kwargs["prompt"])
            return SimpleNamespace(data=[])
    chart_restyle.redraw_chart(SimpleNamespace(images=Images()), chart, tmp_path / "out.png",
                               model="gpt-image-2.6-flare", quality="high", style_lock_text=world)
    assert seen and seen[0].count(NEW) == expected
