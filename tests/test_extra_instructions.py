"""原稿入力の「画像の指示」（2026-12-09・図解スタジオの「図解スタイルの指示」と同じ）。

- この回の指示を、チャンネル・案件の品質指示を消さずに先頭へ置く（優先させる）
- 指示はジョブの設定に残り、再開・追加生成・手直し（1枚の作り直しの指示）にも引き継ぐ
- 空なら今までどおり（チャンネル・案件の品質指示だけ）
"""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as appmod
import material_store as store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(appmod, "APP_PASSWORD", "")
    monkeypatch.setattr(appmod, "resolve_channel_keys", lambda c: {"openai": "test-only", "gemini": "", "anthropic": ""})

    class NoThread:
        def __init__(self, **kwargs): pass
        def start(self): pass

    monkeypatch.setattr(appmod.threading, "Thread", NoThread)
    appmod.app.config["TESTING"] = True
    client = appmod.app.test_client()
    with client.session_transaction() as session:
        session["material_csrf"] = "test-only"
    return client


def start(client, tmp_path, style, extra):
    p = client.post("/api/material-projects", json={"channel_id": "russia", "title": "指示の確認", "style_id": style},
                    headers={"X-Material-CSRF": "test-only"}).get_json()["project"]
    r = client.post("/start", data={"channel_id": "roshia", "project_id": p["project_id"], "provider": "gpt-image",
                                    "manuscript_text": "モスクワの市場では物価が上がり続けています。" * 10,
                                    "max_diagrams": "2", "extra_instructions": extra})
    assert r.status_code == 200, r.get_data(as_text=True)
    d = tmp_path / "output" / r.get_json()["job_id"]
    return d, store.read(d / "material_context.json")


def test_combine_keeps_channel_instructions_after_the_extra():
    assert appmod._combine_extra_instructions("", "チャンネル") == "チャンネル"
    assert appmod._combine_extra_instructions("  水彩で \n\n 地図は使わない ", "") == "水彩で\n地図は使わない"
    both = appmod._combine_extra_instructions("水彩で", "落ち着いた資料感")
    assert both.startswith(appmod.EXTRA_INSTRUCTIONS_HEAD) and both.index("水彩で") < both.index("落ち着いた資料感")
    assert len(appmod._combine_extra_instructions("あ" * 5000, "")) == appmod.EXTRA_INSTRUCTIONS_MAX


def test_extra_goes_first_and_reaches_resume_and_scene_fixes(client, tmp_path):
    d, context = start(client, tmp_path, "sozai_classic", "冒頭の10文は実写風の写真を中心に")
    saved = context["generation_settings"]
    assert saved["extra_instructions"] == "冒頭の10文は実写風の写真を中心に"
    text = (d / "user_instructions.txt").read_text(encoding="utf-8")
    assert text == saved["user_instructions"]
    assert text.startswith(appmod.EXTRA_INSTRUCTIONS_HEAD) and "#D9E1E8" in text  # チャンネルの品質指示は残る
    args, error = appmod._build_resume_args(d.name)
    assert error is None and args[2] == text
    defaults = appmod._job_defaults(d, appmod.get_channel("roshia"))
    prompt = appmod._build_scene_fix_prompt("モスクワの市場です。", "illustration", 1, "", defaults)
    assert "冒頭の10文は実写風の写真を中心に" in prompt


def test_zukai_look_uses_only_the_extra_and_empty_keeps_old_behaviour(client, tmp_path):
    _, context = start(client, tmp_path, "zukai_studio", "水彩タッチでやわらかく")
    assert context["generation_settings"]["user_instructions"] == "水彩タッチでやわらかく"
    _, context = start(client, tmp_path, "zukai_studio", "")
    assert context["generation_settings"]["user_instructions"] == "" and context["generation_settings"]["extra_instructions"] == ""
    _, context = start(client, tmp_path, "sozai_classic", "")
    assert context["generation_settings"]["user_instructions"] == context["profile"]["user_instructions"]


def test_upload_page_has_the_field_and_restore_button(client):
    html = client.get("/?channel_id=roshia").get_data(as_text=True)
    assert 'name="extra_instructions"' in html and 'id="restoreInstructions"' in html
