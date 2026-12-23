#!/usr/bin/env python3
"""内容判断のASTRA移行と、収集・分解モデルを維持する境界の検証。

受け入れ基準:
- 構図（prompter）は Claude Opus 5.6（2026-12-08 比較で Opus に・12-22 に 5.6 へ）
- ルート判定、chart/map抽出、意味検査はASTRA
- 文の分解とWeb検索はSonnetを維持
- 実際の claude_query 呼び出しに model が渡ること
"""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import prompter  # noqa: E402
import router  # noqa: E402
import splitter  # noqa: E402
import verifier  # noqa: E402
import web_searcher  # noqa: E402


def test_model_assignment_per_stage():
    assert prompter.CLAUDE_MODEL == "claude-opus-5-6", "構図は Opus（2026-12-08）"
    assert router.EXTRACT_MODEL == "gpt-6-astra"
    assert router.CLAUDE_MODEL == "gpt-6-astra"
    assert splitter.CLAUDE_MODEL == "claude-sonnet-5", "分解は Sonnet 据え置き"
    assert web_searcher.CLAUDE_MODEL == "claude-sonnet-5", "Web検索は Sonnet 据え置き"
    assert verifier.CLAUDE_MODEL == "gpt-6-astra"


def test_prompter_batch_calls_opus_high(monkeypatch):
    captured = {}

    def fake_q(client, query, system, **kw):
        captured.update(kw)
        return "[]"
    monkeypatch.setattr(prompter, "claude_query", fake_q)
    prompter.generate_prompts_batch(
        None, [{"no": 1, "sentence": "テスト文。", "type": "illustration"}], title="T")
    assert captured["model"] == "claude-opus-5-6"
    assert captured["effort"] == "high"
    assert captured["workload"] == "assets_plan"
    assert captured["timeout_seconds"] == 180


def test_prompter_effort_env_xhigh_widens_time_limits(monkeypatch):
    monkeypatch.setenv("PROMPTER_EFFORT", "xhigh")
    try:
        m = importlib.reload(prompter)
        captured = {}

        def fake_q(client, query, system, **kw):
            captured.update(kw)
            return "[]"
        monkeypatch.setattr(m, "claude_query", fake_q)
        m.generate_prompts_batch(
            None, [{"no": 1, "sentence": "テスト文。", "type": "illustration"}], title="T")
        assert captured["effort"] == "xhigh"
        assert captured["timeout_seconds"] == 300
        assert m.PROMPTER_ROUND_SECONDS == 330
        # 250場面＝32バッチ。6並列で頼んでも、PC のワーカーが進めるのは同時3本＝11巡 → 11×330+60 秒まで待つ
        assert m.prompter_overall_timeout(32, 6) == 11 * 330 + 60
    finally:
        monkeypatch.delenv("PROMPTER_EFFORT", raising=False)
        importlib.reload(prompter)


def test_prompter_effort_env_rejects_unknown_value(monkeypatch):
    monkeypatch.setenv("PROMPTER_EFFORT", "ultra")
    try:
        m = importlib.reload(prompter)
        assert m.PROMPTER_EFFORT == "high"
        assert m.PROMPTER_BATCH_TIMEOUT_SECONDS == 180
    finally:
        monkeypatch.delenv("PROMPTER_EFFORT", raising=False)
        importlib.reload(prompter)


def test_chart_and_map_extract_call_astra(monkeypatch):
    models = []

    def fake_q(client, query, system, **kw):
        models.append(kw.get("model"))
        return "[]"
    monkeypatch.setattr(router, "claude_query", fake_q)
    router.extract_chart_specs(
        None, [{"no": 1, "sentence": "GDPは500兆円から600兆円に増えた。"}],
        log=lambda *a, **k: None)
    router.extract_map_specs(
        None, [{"no": 2, "sentence": "ロシアからドイツへガスが輸出された。"}],
        log=lambda *a, **k: None)
    assert models and all(m == "gpt-6-astra" for m in models), models


def test_prompter_model_env_override(monkeypatch):
    monkeypatch.setenv("PROMPTER_MODEL", "gpt-6-astra")
    try:
        m = importlib.reload(prompter)
        assert m.CLAUDE_MODEL == "gpt-6-astra", "環境変数で従来の ASTRA に戻せる"
    finally:
        monkeypatch.delenv("PROMPTER_MODEL", raising=False)
        importlib.reload(prompter)  # 他テストへ影響しないよう既定へ復元
