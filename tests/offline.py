"""試験から外へ出さない（2026-12-23 [studio-brushup-20261223]）。import した時点で止める。

手元の PC には契約の CLI や通知の鍵が、サーバーのビルドには AI の中継の鍵がある。試験で差し替えを忘れると、
本物の AI に頼んだり、本物の部屋へ知らせたりしてしまう（12/23 に、pytest から2回・実画面の確認から20回、AI へ届いていた）。
裏のスレッドは試験が終わった後にも動くため、試験ごとの差し替えではなく、最初に1度だけ止めて戻さない。
pytest は conftest.py、実画面の確認（browser_*.py）はそれぞれの先頭から読み込む。
"""
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import subscription_runtime  # noqa: E402

AI_CALLS_BLOCKED = []
for _name in ("CHATWORK_BOT_API_TOKEN", "CHATWORK_API_TOKEN"):
    os.environ.pop(_name, None)
# 手直しの後の自動の見直しは、応答の後に裏で契約の CLI と画像 API を呼ぶ
os.environ["MATERIAL_AUTO_REVIEW"] = "off"


def _no_real_ai(request, *args, **kwargs):
    where = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_stack()
             if "keizai-sentence-tool" in f.filename and "subscription_runtime" not in f.filename]
    AI_CALLS_BLOCKED.append((os.environ.get("PYTEST_CURRENT_TEST", "試験の外"), " < ".join(where[::-1][1:5])))
    raise subscription_runtime.SubscriptionUnavailable("blocked_in_tests")


for _name in ("run_local_request", "_gateway_generate", "run_api_request"):
    setattr(subscription_runtime, _name, _no_real_ai)
subscription_runtime.start_notification_pump = lambda: None
