"""手直し・追加の候補を、返事をした後に裏で見直す。外れたら1回だけ描き直して、別の候補として足す（2026-12-22）。

社長「自分で見直しして、何度もスタッフが生成する手間を省く」→「作って本番に入れて」。合否の決め方は variant_review.py。

- スタッフを待たせない。候補はすぐ出し、見直しの結果は後から候補の札に出す
- 描き直した絵は「自動で直した案」として足す。元の候補は残し、採用は変えない。描き直しは1つの候補につき1回だけ
- 描き直さない時: 判定できなかった／直し方が決まらない／その場面で別の候補を作り始めた／候補を非表示にした／
  前に自動で直した案を選ばなかった、同じ文字の指摘／画像の保存先がいっぱい
- 結果は案件の material_reviews.json に置く。採用・書き出しの記録（material_library.json）の候補は書き換えない
- 裏で動いている間は、本番の入れ替えを待たせる（running_count）
"""
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import material_store as store
import memory_watch
import variant_review

FILE = "material_reviews.json"
WORKERS = 2  # 一括生成の見直し（3並列）と同じ PC の CLI を使うので、増やしすぎない
UNFINISHED = ("checking", "redrawing")
PUBLIC = ("no", "status", "problems", "redraw_id", "redraw_of")

_POOL = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="variant-review")
_LOCK = threading.Lock()
_ACTIVE = set()  # (案件, 候補の番号)。このプロセスで見直している途中のもの
_RUNNING = {"count": 0}


def mode():
    """on＝見直して1回だけ描き直す（既定）／flag＝見直しの結果だけ出す／off＝何もしない。"""
    value = os.environ.get("MATERIAL_AUTO_REVIEW", "on").strip().lower()
    return value if value in ("on", "flag", "off") else "on"


def running_count():
    with _LOCK:
        return _RUNNING["count"]


def _read(d):
    return store.read(Path(d) / FILE, {"version": 1, "revision": 0, "reviews": {}})


def _save(d, candidate_id, **fields):
    try:
        with store.LOCK:
            state = _read(d)
            state["reviews"][candidate_id] = {**state["reviews"].get(candidate_id, {}), **fields, "at": store.now()}
            state["revision"] += 1
            store.save(Path(d) / FILE, state)
    except OSError:
        logging.error("Could not save a variant review")  # 見直しは補助。候補そのものは保存済み


def public(d):
    """画面に出す分だけ。再起動で途中になったものは「未確認」として見せる。"""
    state = _read(d)
    reviews, active = {}, False
    with _LOCK:
        working = {cid for job, cid in _ACTIVE if job == Path(d).name}
    for cid, saved in state["reviews"].items():
        item = {key: saved[key] for key in PUBLIC if key in saved}
        if item.get("status") in UNFINISHED:
            if cid in working:
                active = True
            else:
                item["status"] = "ng" if item.get("problems") else "unknown"
        reviews[cid] = item
    return {"revision": state["revision"], "active": active, "reviews": reviews}


def _status(result):
    return {True: "ok", False: "ng"}.get(result["ok"], "unknown")


def redraw_instruction(result, instruction, has_source):
    """描き直しの依頼文と、元にする絵（"source"＝直す前の絵・"candidate"＝今できた絵）。"""
    if result["from_source"] and has_source:
        # 頼んでいない所まで変わった時は、直す前の絵へ戻って頼み直す
        return "source", (f"{str(instruction).strip()}\n\n前回の描き直しでは次の失敗があった。くり返さないこと：\n- "
                          + "\n- ".join(result["problems"]))
    return "candidate", result["fix"]


def _repeats_known_text(d, source, result):
    """直す前の絵にも同じ文字・同じ種類の見た目の指摘があり、自動で直した案を選ばずに続けた時は、同じ描き直しをくり返さない。"""
    if not source or not result["wrong_text"]:
        return False
    before = _read(d)["reviews"].get(source["id"], {})
    return bool(before.get("redraw_id")) and set(result["wrong_text"]) <= set(before.get("wrong_text") or [])


def start(d, no, candidates, *, source=None, scene, instruction="", redraw=None, wanted=None, prepare=None):
    """候補の見直しを裏で始める。

    scene: {"sentence", "before", "after", "manuscript", "channel"}（"layout": True なら、見た目の基本も見る）
    redraw(もとの候補, 依頼文) → 足した候補（作れなければ None）。渡さなければ見直しだけ。
    wanted(候補) → まだ描き直してよいか（スタッフが次の操作へ進んでいないか）。
    prepare() → 裏の処理の最初に呼ぶ（AI の呼び出しの記録に案件を付ける）。
    """
    if mode() == "off":
        return
    d = Path(d)
    for candidate in candidates:
        with _LOCK:
            if (d.name, candidate["id"]) in _ACTIVE:
                continue
            _ACTIVE.add((d.name, candidate["id"]))
            _RUNNING["count"] += 1
        _save(d, candidate["id"], no=str(no), status="checking", problems=[])
        try:
            _POOL.submit(_run, d, str(no), candidate, source, scene, instruction, redraw, wanted, prepare)
        except RuntimeError:  # 終了の途中
            _finish(d, candidate["id"])


def _finish(d, *candidate_ids):
    with _LOCK:
        for cid in candidate_ids:
            _ACTIVE.discard((d.name, cid))
        _RUNNING["count"] -= 1


def _judge(d, candidate, source, scene, instruction):
    return variant_review.review(
        store.safe_path(d, candidate["filename"]), sentence=scene["sentence"], before=scene["before"],
        after=scene["after"], instruction=instruction, manuscript=scene["manuscript"], channel=scene["channel"],
        source_path=store.safe_path(d, source["filename"]) if source else None, job_id=d.name,
        **({"layout": True} if scene.get("layout") else {}))


@memory_watch.phase("review")
def _run(d, no, candidate, source, scene, instruction, redraw, wanted, prepare):
    current, added = candidate["id"], None
    try:
        if prepare:
            prepare()
        first = _judge(d, candidate, source, scene, instruction)
        found = {"problems": first["problems"], "wrong_text": first["wrong_text"]}
        if not (first["ok"] is False and first["fix"] and redraw and mode() == "on"
                and not _repeats_known_text(d, source, first) and (wanted is None or wanted(candidate))):
            _save(d, current, status=_status(first), **found)
            return
        _save(d, current, status="redrawing", **found)
        base, request = redraw_instruction(first, instruction, bool(source))
        new = redraw(source if base == "source" else candidate, request)
        if not new or new["id"] == current:
            _save(d, current, status="ng")
            return
        added = new["id"]
        with _LOCK:
            _ACTIVE.add((d.name, added))
        _save(d, added, no=no, status="checking", problems=[], redraw_of=current)
        _save(d, current, status="ng", redraw_id=added)
        current = added
        second = _judge(d, new, source, scene, instruction)
        _save(d, added, status=_status(second), problems=second["problems"], wrong_text=second["wrong_text"])
        print(f"[variant-review] {no}: redraw {_status(second)}", flush=True)
    except Exception as exc:
        logging.error("Variant review stopped: %s", type(exc).__name__)
        # 指摘が出た後に止まった時は、その指摘を残す
        known = _read(d)["reviews"].get(current, {}).get("problems")
        _save(d, current, status="ng" if known else "unknown")
    finally:
        _finish(d, candidate["id"], *([added] if added else []))
