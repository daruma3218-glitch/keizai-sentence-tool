"""写した部品（図解スタジオの extractor・prompter・retype）と、素材スタジオをつなぐ。

写した部品は、図解スタジオの utils と job_control の形で AI を呼び、中止を確かめる。中身（どの AI に・どれだけ
考えさせて・何秒待つか）は図解スタジオと同じにし、記録（契約枠の台帳）だけを素材スタジオのロシアの分にする。
"""
import job_control
import subscription_runtime
from utils import get_anthropic_client, parse_json_array, parse_json_object

CHANNEL = "roshia"
TIMEOUT = 900  # 図解スタジオの utils.claude_query と同じ

__all__ = ["JobCancelled", "check_cancel", "claude_query", "get_anthropic_client", "parse_json_array", "parse_json_object",
           "stop_when"]


class JobCancelled(subscription_runtime.RequestCancelled, job_control.JobCancelled):
    """利用者が止めた。AI を呼ぶ部品にも、回の流れ（app）にも「失敗ではない」と伝わる形。"""


def check_cancel(check=None):
    if check:
        check()


def stop_when(job_dir):
    """この回に「生成を止める」が押されたら JobCancelled を出す関数を返す。写した部品の cancel_check に渡す。"""
    def check():
        if job_control.requested(job_dir):
            raise JobCancelled("ジョブを中止しました")
    return check


def claude_query(client, query, system, max_tokens=4096, model="gpt-6-astra", max_retries=3,
                 workload="assets_plan", effort="high", cancel_check=None):
    """図解スタジオの utils.claude_query と同じ頼み方。契約枠の CLI だけを使い、従量の API へは切り替えない。"""
    check_cancel(cancel_check)
    result = subscription_runtime.generate(
        system, query, tool="sentence", channel=CHANNEL, model=model, max_tokens=max_tokens,
        workload=workload, effort=effort, timeout=TIMEOUT, cancel_check=cancel_check)[0]
    check_cancel(cancel_check)
    return result
