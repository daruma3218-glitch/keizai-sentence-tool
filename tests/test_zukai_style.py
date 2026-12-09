"""ロシア解体新書の「図解スタジオと同じ絵」（2026-12-09 三者MTG・zukai_style.py）。

- 図解スタジオ（zukai-tool）の指示の写しが元と一致する（隣に zukai-tool がある時だけ照合）
- 新しく作るロシアの案件の既定（1つ目のテイスト）が「図解スタジオと同じ絵」
- そのテイストでは、素材スタジオの配色（カラーコード）・実写優先の世界観・品質指示を重ねない
- 「これまでの素材スタジオ」を選べば従来の設定のまま。他のチャンネルは変わらない
"""
import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import zukai_style  # noqa: E402
from channel_styles import resolve_style  # noqa: E402
from generator import _build_full_prompt  # noqa: E402
from prompter import _build_user_block  # noqa: E402

ZUKAI = ROOT.parent / "zukai-tool"


def roshia():
    data = json.loads((ROOT / "channels.json").read_text(encoding="utf-8"))
    return next(c for c in data["channels"] if c["id"] == "roshia")


def _literal(path, name, key=None):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            value = ast.literal_eval(node.value)
            return value[key] if key else value
    raise AssertionError(name)


@pytest.mark.skipif(not (ZUKAI / "prompter.py").exists(), reason="zukai-tool が隣にない（本番の検査では照合しない）")
def test_copy_matches_zukai_studio():
    assert zukai_style.WORLDVIEW_ROSHIA_JA == _literal(ZUKAI / "prompter.py", "WORLDVIEW_PRESETS", "roshia")
    source = (ZUKAI / "generator.py").read_text(encoding="utf-8")
    for text in zukai_style.STYLE_HINTS_EN.values():
        assert text in "".join(line.strip().strip('"') for line in source.splitlines()), text[:60]
    rules = (ZUKAI / "prompter.py").read_text(encoding="utf-8")
    for line in zukai_style.TYPE_RULES_JA.splitlines()[1:-1]:
        assert line.strip() in rules, line


def test_new_russia_projects_default_to_zukai_look_and_keep_the_old_one():
    channel = roshia()
    assert channel["styles"][0]["id"] == "zukai_studio"
    new = resolve_style(channel, channel["styles"][0]["id"])
    assert new["style_preset"] == zukai_style.PRESET
    assert new["worldview_mode"] is False and new["worldview_desc"] == "" and new["user_instructions"] == ""
    old = resolve_style(channel, "sozai_classic")
    assert old["style_preset"] == "flat_infographic" and old["worldview_mode"] is True
    assert "#D9E1E8" in old["user_instructions"]
    assert resolve_style(channel, "") == channel["defaults"]


def test_prompter_block_uses_zukai_rules_without_palette_codes():
    block = _build_user_block("", zukai_style.PRESET)
    assert "図解スタジオと同じ絵" in block and "Russian setting" in block and "カラフル可" in block
    assert "#D9E1E8" not in block and "フラットインフォグラフィック" not in block
    assert "#D9E1E8" in _build_user_block("", "flat_infographic")


def test_generator_uses_zukai_style_line_without_preset_palette():
    for kind in ("illustration", "diagram", "chart"):
        prompt = _build_full_prompt("scene", kind, style_preset=zukai_style.PRESET)
        assert zukai_style.STYLE_HINTS_EN[kind].strip() in prompt
        assert "#D9E1E8" not in prompt and "PRESET STYLE" not in prompt
    classic = _build_full_prompt("scene", "diagram", style_preset="flat_infographic")
    assert "#D9E1E8" in classic


def test_scene_fix_prompt_follows_zukai_look():
    import app
    defaults = {"style_preset": zukai_style.PRESET, "worldview_desc": "", "user_instructions": ""}
    text = app._build_scene_fix_prompt("モスクワの市場で人々が並んでいます。", "illustration", 1, "", defaults)
    assert zukai_style.SCENE_FIX_ILLUSTRATION_EN in text and zukai_style.SCENE_FIX_WORLD_EN in text
    assert "should not become cute" not in text
    classic = app._build_scene_fix_prompt("モスクワの市場で人々が並んでいます。", "illustration", 1, "",
                                          {"style_preset": "flat_infographic", "worldview_desc": "x"})
    assert "should not become cute" in classic and zukai_style.SCENE_FIX_WORLD_EN not in classic


def test_zukai_preset_is_accepted_by_pipeline():
    from pipeline import VALID_STYLES
    assert zukai_style.PRESET in VALID_STYLES
