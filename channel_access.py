"""決めた人には、決めたチャンネルだけを見せる（2026-12-26 社長：編集の担当を、受け持ちのチャンネルにだけ入れる）。

ログイン（Cloudflare Access）で決められるのは「素材スタジオに入れるか」までで、入った人には全チャンネルが見える。
ここでは、控えに載っている人だけを、受け持ちのチャンネルに絞る。載っていない人は、今までどおり全部使える。

- 控えは保存先の channel_limits.json。メールは書かず、メールの SHA-256 と、チャンネルの名前だけを置く。Git には入れない。
- 絞られた人は「許した入口」だけを通す。あとから足した入口は、ここに書くまで開かない（書き忘れても漏れない）。
- 制作・案件・操作の番号が付いた入口は、その番号のチャンネルを毎回確かめる。分からない物は通さない。
- 控えが壊れて読めない時は、前に読めた中身で続ける。それも無ければ、だれも通さない（黙って全部を見せない）。

控えを直す時：python channel_access.py --root <保存先> list | add <SHA-256> russia | remove <SHA-256>
（<保存先> は output の1つ上のフォルダー。直した後は、/version の channel_limited_people が変わったのを必ず見る）
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path
from urllib.parse import urlencode

import cloudflare_access
import material_store as store

FILE = "channel_limits.json"
PERSON = re.compile(r"[0-9a-f]{64}")
OTHER = "ほかのチャンネルの回"
RECORDS = ("material_context.json", "job.json", "manifest.json")

# だれの物でもない入口（部品・診断・ログイン）
ALWAYS = {"static", "version", "google_privacy", "material_tutorial", "login", "logout"}
# 番号の付かない入口のうち、絞られた人も使うもの。一覧は、それぞれの画面で受け持ちの分だけにする
OPEN = {"index", "start_job", "scene_fix_page", "api_scene_fix", "compare_jobs", "history_index",
        "materials.home", "materials.diagram", "materials.guide", "materials.generation_board",
        "materials.create", "materials.trello_source", "materials.display_name"}
# チャンネルを選んでいない時は、受け持ちのチャンネルを付けて開き直す入口（引数の名前）
CHOOSE = {"materials.home": "channel", "index": "channel_id", "scene_fix_page": "channel_id"}
# 本文でチャンネルを受け取る入口
FORMS = {"start_job", "api_scene_fix"}

_log = logging.getLogger(__name__)
_LOCK = threading.Lock()
_SEEN = {"path": "", "stamp": None, "people": {}}
_JOBS: dict = {}  # フォルダー → (3つの記録の印, チャンネル)。絵を何百枚も並べる画面で、大きな記録を毎回読まない


class Unreadable(Exception):
    """だれを絞るかの控えが読めない。"""


def person(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


def _parse(data) -> dict:
    if not isinstance(data, dict):
        raise ValueError("not a mapping")
    found = {}
    for who, channels in data.items():
        if (not PERSON.fullmatch(who) or not isinstance(channels, list) or not channels
                or any(item not in store.CHANNELS for item in channels)):
            raise ValueError("unknown entry")
        found[who] = frozenset(channels)
    return found


def people(root) -> dict:
    """{メールの SHA-256: 受け持ちのチャンネル}。控えが無い所（手元・試験）では空。"""
    path = Path(root) / FILE
    with _LOCK:
        known = _SEEN["people"] if _SEEN["path"] == str(path) else None
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            if known is not None and _SEEN["stamp"] == stamp:
                return known
            found = _parse(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return known or {}  # 一度読めた控えが消えても、このプロセスの間は絞ったままにする
        except (OSError, ValueError) as exc:
            _log.error("channel limits could not be read (%s)", type(exc).__name__)
            if known is None:
                raise Unreadable from exc
            return known
        _SEEN.update(path=str(path), stamp=stamp, people=found)
        return found


def count(root):
    try:
        return len(people(root))
    except Unreadable:
        return None


def own():
    """いま開いている人の受け持ち。None は、絞られていない人（と、画面の外で動く処理）。"""
    from flask import g, has_request_context
    return g.get("own_channels") if has_request_context() else None


def sources() -> set:
    """受け持ちのチャンネルの、フォームと channels.json で使う名前（russia ではなく roshia）。"""
    return {store.CHANNELS[key]["source_id"] for key in own() or ()}


def may(channel_id) -> bool:
    mine = own()
    return mine is None or store.ALIASES.get(channel_id, channel_id) in mine


def _stamp(path):
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return None


def job_channels(module, job_id) -> frozenset:
    """制作の記録に書かれたチャンネル。食い違っていれば両方を返す（どちらかが受け持ちの外なら通さない）。"""
    folder = module._safe_job_dir(job_id)
    if not folder or not folder.is_dir():
        return frozenset()
    stamps = tuple(_stamp(folder / name) for name in RECORDS)
    known = _JOBS.get(str(folder))
    if known and known[0] == stamps:
        return known[1]
    found = set()
    for name in RECORDS:
        record = store.read(folder / name, {})
        if not isinstance(record, dict):
            raise ValueError("unexpected record")
        for key in ("channel_id", "source_channel_id"):
            if isinstance(record.get(key), str) and record[key]:
                found.add(store.ALIASES.get(record[key], record[key]))
    if len(_JOBS) >= 500:
        _JOBS.clear()
    _JOBS[str(folder)] = stamps, frozenset(found)
    return frozenset(found)


def _within(find) -> bool:
    mine = own()
    if mine is None:
        return True
    try:
        found = find()
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return bool(found) and found <= mine


def may_job(module, job_id) -> bool:
    return _within(lambda: job_channels(module, job_id))


def may_project(module, project_id) -> bool:
    return _within(lambda: {store.get_project(module.OUTPUT_ROOT, project_id)["channel_id"]})


def may_operation(module, op_id) -> bool:
    """時間のかかる操作の結果。記録がまだ無い時は、入口の「受け付けられていません」の返事に任せる。"""
    if own() is None:
        return True
    import studio_operations
    if not studio_operations.OPERATION_ID.fullmatch(op_id or ""):
        return True
    record = studio_operations.record(module, op_id)
    if record is None:
        return True
    if record.get("job_id"):
        return may_job(module, record["job_id"])
    return bool(record.get("channel_id")) and may(record["channel_id"])


def plain(message):
    """順番待ちの文に入る「いま「題」（名前さん）を作成中」を、絞られた人には題と名前なしで見せる。"""
    if own() is None or not isinstance(message, str):
        return message
    # 長い題は、文が途中で切れて「を作成中。」が無いことがある。その時は、題から後ろを全部落とす
    return re.sub(r"いま「(?:.*を作成中。|.*)", "いま別の回を作成中。", message, flags=re.S)


def _refuse():
    from flask import jsonify, render_template, request
    names = "・".join(ch["name"] for key, ch in store.CHANNELS.items() if key in own())
    text = "このページは開けません。素材スタジオで使えるのは「" + names + "」です。"
    if request.method in {"GET", "HEAD"} and not request.path.startswith("/api/"):
        body = render_template("material_limited.html", names=names, csrf="", home=sorted(own())[0])
        return body, 403, {"Cache-Control": "private, no-store"}
    return jsonify(error=text), 403, {"Cache-Control": "no-store"}


def _allowed(module) -> bool:
    from flask import request
    endpoint, numbers = request.endpoint, request.view_args or {}
    mine = own()
    checks = {"job_id": may_job, "record_id": may_job, "project_id": may_project, "op_id": may_operation}
    named = [name for name in checks if name in numbers]
    if not named and endpoint not in OPEN:
        return False
    if not all(checks[name](module, numbers[name]) for name in named):
        return False

    def inside(values):
        return (all(may(v) for name in ("channel", "channel_id") for v in values.getlist(name) if v)
                and all(may_project(module, v) for v in values.getlist("project_id") if v)
                and all(may_job(module, v) for v in values.getlist("from") if v))

    if not inside(request.args):
        return False
    if endpoint == "compare_jobs":
        return all(may_job(module, v.strip()) for value in request.args.getlist("jobs") for v in value.split(",") if v.strip())
    if endpoint == "materials.diagram" and not request.args.get("channel"):
        return "russia" in mine  # 以前の図解（図解スタジオの画面）は、ロシアの物だけ
    if endpoint == "materials.trello_source" and not named:
        return bool(request.args.get("channel"))
    if endpoint in FORMS:
        request.get_data()  # 先に本文を控える。控えずにフォームを読むと、裏で動かす操作へ本文を渡せなくなる
        # 一覧に無い名前は「共通」の設定で作られてしまうので、受け持ちの名前と同じ物だけを通す
        chosen = request.form.getlist("channel_id")
        return bool(chosen) and set(chosen) <= sources() and inside(request.form)
    if endpoint == "materials.create":
        body = request.get_json(silent=True)
        return isinstance(body, dict) and isinstance(body.get("channel_id"), str) and may(body["channel_id"])
    return True


def guard(module):
    """全部の入口の前で動く。絞られていない人は、すぐ通す。"""
    from flask import g, jsonify, redirect, request
    if request.endpoint is None or request.endpoint in ALWAYS:
        return None
    try:
        limited = people(module.OUTPUT_ROOT)
    except Unreadable:
        return jsonify(error="だれがどのチャンネルを使えるかの設定を読めないため、開けません。管理者にお知らせください。"), 503, {
            "Cache-Control": "no-store"}
    if not limited:
        return None
    email = cloudflare_access.verified_email(request.headers)
    if not email and cloudflare_access.required():
        # 直前の確認は通ったのに、ここで証明の期限が切れた時。だれか分からないまま「絞られていない人」にしない
        return jsonify(error="ログインの期限が切れました。画面を読み込み直してください。"), 401, {"Cache-Control": "no-store"}
    mine = limited.get(person(email)) if email else None
    if mine is None:
        return None
    g.own_channels = mine
    choose = CHOOSE.get(request.endpoint)
    if choose and request.method in {"GET", "HEAD"} and not request.args.get(choose):
        # 案件の番号だけで開いた時も付ける（試しの案件は「案件なし」として扱われ、全チャンネルの画面になるため）
        first, project = sorted(mine)[0], request.args.get("project_id")
        if project:
            if not may_project(module, project):
                return _refuse()
            first = store.get_project(module.OUTPUT_ROOT, project)["channel_id"]
        value = first if choose == "channel" else store.CHANNELS[first]["source_id"]
        rest = [(k, v) for k, v in request.args.items(multi=True) if k != choose]
        return redirect(request.path + "?" + urlencode([(choose, value), *rest]))
    return None if _allowed(module) else _refuse()


def save(root, found: dict):
    path = Path(root) / FILE
    data = json.dumps({who: sorted(channels) for who, channels in found.items()}, indent=1).encode("ascii")
    _parse(json.loads(data))
    temporary = path.with_name(path.name + ".new")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _main():
    import argparse
    parser = argparse.ArgumentParser(description="だれを、どのチャンネルに絞るか")
    parser.add_argument("--root", required=True, help="保存先（output の1つ上のフォルダー。本番は /data）")
    parser.add_argument("action", choices=("list", "add", "remove"))
    parser.add_argument("who", nargs="?", default="", help="メール（小文字）の SHA-256")
    parser.add_argument("channels", nargs="*")
    args = parser.parse_args()
    if not (Path(args.root) / "output").is_dir():
        parser.error("保存先が違います。output の1つ上のフォルダーを指定してください（ここに置いても効きません）")
    found = dict(people(args.root))
    if args.action == "add":
        found[args.who] = frozenset(args.channels)
    elif args.action == "remove":
        del found[args.who]
    if args.action != "list":
        save(args.root, found)
    for who, channels in people(args.root).items():
        print(who[:12] + "…", ",".join(sorted(channels)))
    print(len(people(args.root)), "人を絞っている")


if __name__ == "__main__":
    _main()
