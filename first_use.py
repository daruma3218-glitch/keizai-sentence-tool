"""最初に描いた絵を、そのまま採用できた割合（2027-01-01 社長：直した作り方の効き目を、回ごとに見えるようにする）。

数えるだけで、絵は作らず、AI も呼ばない。読むのは、素材選びの画面が保存した記録だけ。
- 1つの場面で採用した絵を、最初の絵そのまま（same）・最初の絵を直した絵（fixed）・別の絵（other）に分ける。
- 割合 = same ÷（same + fixed + other）。採用していない場面と、最初の絵が無かった場面は入れない。
- 手で数えた時の方法と、そこからの違いは outputs/production-efficiency-20261224/first-image/count_first_use.md。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import material_store as store

JST = timezone(timedelta(hours=9))
SINCE = "20270101"  # この日から後に作り始めた回が、作り方を直した後（回の番号の頭の日付）
# 直す前の数（2027-01-01 に数えた）。直した後の回を、これと比べる。同じ番号の回が一覧にある間は、その回の今の数を使う。
# diagram は、比べるのが図解の回か、場面ごとの素材の回か
BEFORE = {
    "economy": {"id": "20261225_073858_047dae", "diagram": False, "title": "2026/12/25に作った回",
                "about": "287場面（最初の絵 282）", "same": 98, "fixed": 9, "other": 86, "none": 89, "chosen": 193},
    "russia": {"id": "", "diagram": True, "title": "図解スタジオで作った29回 ↗", "new_tab": True, "unit": "枚",
               "href": "https://zukai.apprendre.jp/materials/diagram/history#first-use", "about": "2026年10月〜12月",
               "same": 246, "fixed": 536, "other": "―", "none": "―", "chosen": 782},
}
SHOWN = 5  # 採用がこれより少ない回は、試しに選んだだけかもしれないので出さない
ENOUGH = 20  # 直した後の採用がこれより少ないうちは、割合で比べない

FIRST = re.compile(r"生成した素材|札なしの写真|.+・第\d+案")  # material_store._originals が付ける名前
REMADE = "作り直す前の素材"  # 進捗の画面で作り直す時に、上書きの前に残した絵
HURRY = 5  # 秒。この間隔より短く続けて押した採用は、見比べずに選んだとみる

_SEEN: dict = {}  # フォルダー → (記録の印, まとめ)。記録が変わった回だけ数え直す


def _drawn(items):
    """(最初の絵の id, 作り直した絵も入れた id)。

    進捗の画面で作り直した絵も、同じ「生成した素材」の名前で後ろに並ぶ。同じ名前の2枚目からと、
    「作り直す前の素材」の後ろは、作り直した絵とみる。
    """
    first, names, drawn, over = set(), set(), set(), False
    for item in items:
        label = item.get("label") or ""
        if label == REMADE:
            if not over and not first:
                first.add(item["id"])  # 素材選びの画面を開く前に作り直した場面は、これが最初の絵
            drawn.add(item["id"])
            over = True
        elif FIRST.fullmatch(label):
            over = over or label in names
            if not over:
                first.add(item["id"])
                names.add(label)
            drawn.add(item["id"])
    return first, drawn


def _hurried(library, chosen):
    """採用した場面のうち、続けて押しただけの場面の割合。chosen は {場面: 採用した絵}。"""
    last, times = {}, []
    for entry in library.get("history") or []:
        # 2026年10月の記録には、どの絵を採用したか（candidate_id）が無い。その時は、その場面で最後に押した時刻を使う
        picked = entry.get("candidate_id", "")
        if entry.get("action") in {"select", "append"} and picked is not None:
            at, no = datetime.fromisoformat(entry["at"]).timestamp(), str(entry.get("no"))
            times.append((at, no))
            if no in chosen and picked in ("", chosen[no]):
                last[no] = at
    near = {no for no, at in last.items() if any(no != other and abs(at - then) <= HURRY for then, other in times)}
    return len(near) / len(chosen) if chosen else 0


def count(rows, library):
    """1つの回の数。rows は場面、library は素材選びの記録。"""
    got = dict(scenes=len(rows), first=0, same=0, fixed=0, other=0, none=0)
    candidates, selections, chosen = library["candidates"], library["selections"], {}
    for row in rows:
        no = str(row.get("no"))
        first, drawn = _drawn(candidates.get(no) or [])
        if not first:
            continue  # はじめは絵を付けなかった場面。後から付けた絵は、最初の絵の良し悪しと関係ない
        got["first"] += 1
        picked = selections.get(no)
        if not picked:
            got["none"] += 1
            continue
        chosen[no] = picked
        item = next((c for c in candidates[no] if c["id"] == picked), None)
        root = store.first_version(library, no, item).get("id")
        got["same" if picked in first else "fixed" if root in drawn else "other"] += 1
    got["chosen"] = len(chosen)
    # 見比べずに続けて押しただけの回は、絵が良かったのか分からない。数は見せて、比べる時には使わない
    got["hurried"] = bool(chosen) and got["fixed"] + got["other"] <= len(chosen) * .05 and _hurried(library, chosen) >= .9
    return got


def _stamp(path):
    try:
        found = path.stat()
    except FileNotFoundError:
        return None
    return found.st_ino, found.st_size, found.st_mtime_ns


def summary(folder):
    """素材選びの記録の要点。読めない記録は OSError / ValueError。

    記録は1回で数 MB になる。制作履歴を開くたびに全部の回を読み直さないよう、変わっていない回は前の結果を返す。
    """
    paths = [folder / name for name in ("material_library.json", "rows_progress.json", "manifest.json")]
    stamps = tuple(map(_stamp, paths))
    known = _SEEN.get(str(folder))
    if known and known[0] == stamps:
        return known[1]
    library = store.read(paths[0], {})
    if not isinstance(library, dict):
        raise ValueError("Unexpected snapshot")
    selections = library.get("selections", {})
    found = {key: library[key] for key in ("updated_at", "created_at") if key in library}
    found.update(selected=len(selections) if isinstance(selections, dict) else 0, use=None, unread=False)
    if found["selected"]:
        try:
            found["use"] = count(store.source_rows(folder), library)
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            # 壊れた記録で、一覧まで開けなくしない。次に開いた時に、もう一度読む
            return {**found, "unread": True}
    if len(_SEEN) >= 500:
        _SEEN.clear()
    _SEEN[str(folder)] = stamps, found
    return found


def percent(same, chosen):
    return int(same * 100 / chosen + .5)


def _day(job_id):
    """回の番号（サーバーの時刻）から、作り始めた日（日本時間）。"""
    try:
        return datetime.strptime(job_id[:15], "%Y%m%d_%H%M%S").astimezone(JST).strftime("%Y/%m/%d")
    except ValueError:
        return ""


def _line(job, before):
    """表の1行。比べる数に入れない回には、理由（note）を付ける。"""
    use = job["use"]
    why = ("数秒おきに続けて採用した回" if use["hurried"] else "" if job["diagram"] == before["diagram"]
           else "図解の回" if job["diagram"] else "場面ごとの素材の回")
    return {**job, **use, "percent": percent(use["same"], use["chosen"]), "after": job["id"][:8] >= SINCE,
            "about": f"{_day(job['id'])}　{use['scenes']}場面（最初の絵 {use['first']}）",
            "note": why and why + "なので、比べる数に入れていません", "counted": not why}


def table(channel_id, jobs):
    """制作履歴に出す表。jobs は {id, title, own_title, href, diagram, use, unread}。直す前と比べないチャンネルでは None。"""
    before = BEFORE.get(channel_id)
    if not before:
        return None
    rows = sorted((_line(job, before) for job in jobs if job["use"] and job["use"]["chosen"] >= SHOWN),
                  key=lambda row: row["id"], reverse=True)
    later = [row for row in rows if row["after"] and row["counted"]]
    same, chosen = sum(row["same"] for row in later), sum(row["chosen"] for row in later)
    old = [row for row in rows if not row["after"]]
    base = next((row for row in old if row["id"] == before["id"]), None)
    if not base:  # 比べる元の回が、この一覧に無い（ほかのスタジオで作った回・消した回）
        base = {**before, "percent": percent(before["same"], before["chosen"]), "counted": True}
        old.insert(0, base)
    return {"after": [row for row in rows if row["after"]], "before": old, "base": base, "shown": SHOWN,
            "later": {"jobs": len(later), "same": same, "chosen": chosen,
                      "percent": percent(same, chosen) if chosen >= ENOUGH else None},
            "unread": sum(bool(job["unread"]) for job in jobs)}
