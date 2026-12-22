"""テスト共通の設定。"""
import pytest


@pytest.fixture(autouse=True)
def _no_wikimedia_wait(monkeypatch):
    # 本番は Wikimedia へ1秒に1件（commons_searcher.WIKIMEDIA_MIN_INTERVAL）。テストでは待たない
    import commons_searcher
    monkeypatch.setattr(commons_searcher, "WIKIMEDIA_MIN_INTERVAL", 0.0)


@pytest.fixture(autouse=True)
def _no_background_review(monkeypatch):
    # 手直しの後の自動の見直しは、応答の後に裏で契約の CLI と画像 API を呼ぶ。試験が終わった後に本物を
    # 呼ばないよう、いつもは止めておく（test_variant_review.py だけが、偽の判定役と一緒に動かす）
    monkeypatch.setenv("MATERIAL_AUTO_REVIEW", "off")
