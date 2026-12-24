"""テスト共通の設定。"""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from offline import AI_CALLS_BLOCKED  # noqa: E402  読み込んだ時点で、本物の AI と Chatwork を止める


def pytest_terminal_summary(terminalreporter):
    if AI_CALLS_BLOCKED:
        terminalreporter.write_line(f"本物の AI を呼ぼうとした試験（止めました）: {len(AI_CALLS_BLOCKED)} 回")
        for test, where in AI_CALLS_BLOCKED:
            terminalreporter.write_line(f"[ai-blocked] {test} :: {where}")


@pytest.fixture(autouse=True)
def _no_wikimedia_wait(monkeypatch):
    # 本番は Wikimedia へ1秒に1件（commons_searcher.WIKIMEDIA_MIN_INTERVAL）。テストでは待たない
    import commons_searcher
    monkeypatch.setattr(commons_searcher, "WIKIMEDIA_MIN_INTERVAL", 0.0)


@pytest.fixture(autouse=True)
def _no_memory_cleanup(monkeypatch):
    # 本番（512MB）は絵を1枚扱うたびに、使い終えたメモリを OS へ返す。1回0.1秒ほどかかり、試験の時間の半分を占めていた
    import image_memory
    monkeypatch.setattr(image_memory, "release_unused_memory", lambda: None)


@pytest.fixture(autouse=True)
def _no_background_review(monkeypatch):
    # 手直しの後の自動の見直しは、応答の後に裏で契約の CLI と画像 API を呼ぶ。試験が終わった後に本物を
    # 呼ばないよう、いつもは止めておく（test_variant_review.py だけが、偽の判定役と一緒に動かす）
    monkeypatch.setenv("MATERIAL_AUTO_REVIEW", "off")
