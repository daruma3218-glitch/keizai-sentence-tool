"""ロシア解体新書の図解モードを、図解スタジオと同じ選び方・設計・描き方で作る（2026-12-24）。

条件は「図解スタジオと同じ絵」（2026-12-09）。要所の選び方・絵の設計・画像AIへの指示は、図解スタジオの写し
（zukai_port/）をそのまま使う。ここにあるのは、それを素材スタジオの回の形に合わせる所だけ。
- 1か所を1場面（行）にする。最初の案は必ず images/{場面の番号}.png（採用・書き出し・片付けがこの名前で探す）
- 描く前に計画を1回だけ保存する。再開は足りない絵だけを描くので、料金が二重にかからない
- 素材スタジオの共通の決まり（画風の文・明るい背景の文・黒い背景の見張り）は通さない。足すと同じ絵でなくなる
- 実写風の「イメージ」の印は、図解スタジオでも必ず入れるので、ここでも入れる（photo_mark.py・2026-12-25）
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import errno
import functools
import logging
import os
import re
from pathlib import Path
import time
import unicodedata

import generator
import image_errors
import material_store as store
from channel_diagrams import ENGINE, ENGINE_MODES
from diagram_production import check_space, finish
from image_files import NO_SPACE, STORAGE_FULL
from image_memory import effective_concurrency
from image_transport import consume_openai_image
from russia_map_renderer import render_map_file
from subscription_runtime import SubscriptionUnavailable
from zukai_port import bridge, candidates, edit_prompts, extractor, frame, picture, prompter, retype, type_feedback

WORLDVIEW = "roshia"
POINTS, PLAN = "diagram_points.json", "diagram_plan.json"
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)  # 記録が無い・壊れている・書きかけ
BEFORE = "manifest_before.json"  # 完成した回で、描けなかった絵だけを描いている間の、前の完成の記録
LABELS = {"diagram": "図解", "illustration": "イラスト", "realphoto": "実写風", "map": "地図", "chart": "グラフ"}
MAP_CREDIT = "Natural Earth（日本の立場版）"
EDIT_MODEL = "gpt-image-2.6-sunburst"  # 手直しは、細かな編集に強いモデル（図解スタジオの既定と同じ）
ATTEMPTS = 3
REQUEST_SECONDS = 180
OUTAGE = 8  # 続けてこの枚数が描けなければ、画像AIが止まっているとみなす（安全の決まりで断られた絵は数えない）
AI_STOPPED = ("AI（原稿の読み取り・図の設計）が応答しなかったため、画像を作る前に止めました。画像の料金はかかっていません。"
              "少し待って「残りの生成を再開」からもう一度お試しください。続く時は管理者に連絡してください。")


# ---- 計画 ----

def _squeeze(text):
    """空白と記号を除いた文字の並びと、それぞれが元の何文字目だったか。"""
    kept, where = [], []
    for at, char in enumerate(text):
        for part in unicodedata.normalize("NFKC", char).lower():
            if unicodedata.category(part)[0] not in "PSZC":
                kept.append(part)
                where.append(at)
    return "".join(kept), where


def locate(manuscript, excerpts):
    """抜粋ごとに、それが載っている原稿の段落を返す。原稿に見つからない抜粋は None。

    抽出は「原文のまま」と頼んでいるだけなので、AI が言い換えることがある。空白と記号の違いは無視して探す。
    """
    body, where = _squeeze(manuscript)
    found, after = [], 0
    for excerpt in excerpts:
        key, _ = _squeeze(excerpt)
        at = body.find(key, after) if key else -1
        if key and at < 0:
            at = body.find(key)  # 順番が前後した時は、頭から探し直す
        if at < 0:
            found.append(None)
            continue
        after = at
        start, end = where[at], where[at + len(key) - 1] + 1
        top = manuscript.rfind("\n", 0, start) + 1
        bottom = manuscript.find("\n", end)
        bottom = len(manuscript) if bottom < 0 else bottom
        if bottom - top > 1200:  # 改行の無い原稿では、前後300字ほどを、文の切れ目で切り出す
            if start - 300 > top:
                cut = re.search("[。！？]」?", manuscript[start - 300:start])
                top = start - 300 + (cut.end() if cut else 0)
            if end + 300 < bottom:
                cut = re.search(".*[。！？]」?", manuscript[end - 1:end + 300], re.S)
                bottom = end - 1 + cut.end() if cut else end + 300
        found.append(manuscript[top:bottom].strip())
    return found


def _show_title(p, own):
    """画面の題は案件の題のまま。原稿から決めたこの回の題も渡す（1本を章ごとに作るので、これが無いと見分けられない）。

    図解スタジオの使い方と同じく、題も案件カードも入れずに始めた時は、原稿から決めた題が案件の題になる。
    """
    p.title_override = store.settle_title(p.output_dir, own) or p.title_override
    p.title_callback(p.title_override or own, diagram_title=own)


def read_points(p, options, check):
    """原稿を読み、図にする要所を選ぶ。選び終えたら保存する（設計で止まっても、選び直さずに続けられる）。"""
    saved = store.read(p.output_dir / POINTS)
    if saved is not None:
        if saved.get("target") != options["target_count"] or not saved.get("excerpts"):
            raise ValueError("保存した要所の記録を確認できません。")
        _show_title(p, saved["title"])
        return saved
    p._progress(1, "原稿の全体を読んでいます…", 3)
    client = bridge.get_anthropic_client()
    analysis = extractor.analyze_manuscript(client, p.manuscript_text, log=p._log, cancel_check=check)
    # 一覧の形が崩れた答え（一覧が無い・数字が混じる）でも、要所選びに渡せる形にそろえる
    for key in ("sections", "keywords"):
        listed = analysis.get(key)
        analysis[key] = [v if isinstance(v, str) else str(v) for v in listed] if isinstance(listed, list) else []
    title = str(analysis.get("title") or "").strip() or p.title_override or "無題"
    _show_title(p, title)
    p._progress(1, f"図にする要所を {options['target_count']} か所選んでいます…", 10)
    # 種類を直した例（「この文は地図ではない」など）を、次の回の判断に渡す
    examples = type_feedback.examples(p.output_dir.parent)
    if examples:
        p._log("extract", f"種類を直した例 {len(examples)} 件を、判断の参考に渡します")
    excerpts = extractor.extract_visual_points(
        client, p.manuscript_text, analysis, target_count=options["target_count"],
        user_instructions=p.user_instructions, log=p._log, cancel_check=check, type_examples=examples,
        worldview_preset=WORLDVIEW)
    if not excerpts:
        raise ValueError("図にする箇所を選べませんでした。画像はまだ作っていないので、画像の料金はかかっていません。"
                         "少し待って「残りの生成を再開」からもう一度お試しください。")
    saved = dict(target=options["target_count"], title=title, analysis=analysis, excerpts=excerpts)
    store.save(p.output_dir / POINTS, saved)
    return saved


def _rows(p, excerpts):
    """要所を、素材スタジオの場面（行）の形にする。"""
    chapters, positions, rows = {}, {}, []
    paragraphs = locate(p.manuscript_text, [str(e.get("excerpt") or "") for e in excerpts])
    for no, (excerpt, paragraph) in enumerate(zip(excerpts, paragraphs), 1):
        text = str(excerpt.get("excerpt") or "").strip()
        chapter = str(excerpt.get("section") or "").strip() or "原稿"
        chapters.setdefault(chapter, len(chapters))
        positions[chapter] = positions.get(chapter, -1) + 1
        rows.append(dict(no=no, sentence=text, chapter_title=chapter, chapter_index=chapters[chapter],
                         block_index=positions[chapter], sentence_index=0, block_text=paragraph or text,
                         display="image", status="pending", route_reason="図解モードで選んだ要所",
                         keypoint=str(excerpt.get("keypoint") or ""),
                         allowed_terms=[t for t in excerpt.get("allowed_terms") or [] if isinstance(t, str)],
                         **{k: excerpt[k] for k in ("map_focus", "map_alt", "map_limited") if excerpt.get(k)},
                         **({} if paragraph else {"unmatched": True})))
    return rows


def make_plan(p, options):
    check = bridge.stop_when(p.output_dir)
    try:
        points = read_points(p, options, check)
        excerpts = points["excerpts"]
        p._progress(2, f"{len(excerpts)}か所の図を設計しています…", 20)
        no_text = bool(p.no_image_text)
        designs = prompter.generate_all_prompts(
            bridge.get_anthropic_client(), excerpts, title=points["title"], user_instructions=p.user_instructions,
            worldview_preset=WORLDVIEW, no_text_mode=no_text, max_workers=5, log=p._log,
            candidate_mode=options["candidate_mode"], map_mode="data", cancel_check=check)
    except SubscriptionUnavailable as exc:
        p._log("error", "AIが応答しなかったため、画像を作る前に止めました", str(exc)[:300])
        raise RuntimeError(AI_STOPPED) from exc
    rows = _rows(p, excerpts)
    missing = [r["no"] for r in rows if r.get("unmatched")]
    if missing:
        p._log("warn", f"原稿と一字一句が同じでない抜粋が {len(missing)} か所あります", "№" + "・".join(map(str, missing[:30])))
    scene = {excerpt["index"]: no for no, excerpt in enumerate(excerpts, 1)}
    targets, seen = [], {}
    for entry in candidates.expand(designs, options["candidate_mode"], "data", no_text=no_text):
        no = scene[entry["group"]]
        variant = seen[no] = seen.get(no, -1) + 1
        drawn = entry.get("render") == "map"
        targets.append(dict(index=no + variant * len(rows), scene=no, variant=variant, type=entry["type"],
                            engine="render" if drawn else "ai", prompt=entry.get("prompt", ""),
                            excerpt=entry.get("excerpt", ""), section=entry.get("section", ""),
                            keypoint=entry.get("keypoint", ""), allowed_terms=entry.get("allowed_terms") or [],
                            no_text=bool(entry.get("no_text")), fallback=bool(entry.get("fallback")),
                            # scene は場面の番号に使っているので、時代・場所・人物は setting に残す（作り直しで渡し直す）
                            **({"setting": entry["scene"]} if entry.get("scene") else {}),
                            **({"map_spec": entry.get("map_spec") or {}} if drawn else {})))
    for target in targets:
        if not target["variant"]:
            rows[target["scene"] - 1].update(route=target["type"], type=target["type"], engine=target["engine"],
                                             prompt=target["prompt"], prompt_fallback=target["fallback"])
    return dict(engine=ENGINE, options=options, title=points["title"], rows=rows, targets=targets)


def _agrees(plan, options, channel):
    """保存した計画が、この回の設定と番号の決まりに合っているか。"""
    rows, targets = plan.get("rows") or [], plan.get("targets") or []
    if (plan.get("engine") != ENGINE or plan.get("options") != options or options.get("channel") != channel
            or not rows or len(rows) > options["target_count"] or [r["no"] for r in rows] != list(range(1, len(rows) + 1))):
        return False
    found = {}
    for t in targets:
        if t["index"] != t["scene"] + t["variant"] * len(rows):
            return False
        found.setdefault(t["scene"], []).append(t["variant"])
    most = ENGINE_MODES[options["candidate_mode"]]
    return set(found) == {r["no"] for r in rows} and all(
        sorted(v) == list(range(len(v))) and len(v) <= most for v in found.values())


# ---- 描く ----

def image_client(key):
    import openai
    return openai.OpenAI(api_key=key, timeout=REQUEST_SECONDS, max_retries=0)


def draw(client, item, path, model, quality="medium", attempts=ATTEMPTS, wait=None):
    """画像AIで1枚を描く。戻り値は (できたか, 失敗の文)。直る見込みのある失敗だけ、3回まで頼み直す。"""
    photo = item["type"] == "realphoto"
    prompt = picture._build_full_prompt(item["prompt"], item["type"], item.get("allowed_terms") or [], bool(item.get("no_text")))
    wide = photo or item["prompt"].startswith(prompter.BRIEF_MARK)  # 組み立て済みの指示は、はじめから 16:9 で描く（左右に帯を足さない）
    error = ""
    for attempt in range(attempts):
        done, error = generator._sync_generate_image_openai(
            client, prompt, Path(path), model_name=model, size=picture.PHOTO_SIZE if wide else "1536x1024",
            quality=quality, fill="photo" if photo else "pad", light_background=False, photo=photo)
        if done or error == STORAGE_FULL or image_errors.lasting(error):
            break
        if attempt + 1 < attempts:
            # 図解スタジオと同じ間隔（混雑は30・60秒、ほかは3・5秒）。描く部品が中で12秒・3秒待った後の残り
            (wait or time.sleep)(18 + 30 * attempt if image_errors.busy(error) else 2 * attempt)
    return done, "" if done else error or "max retries exceeded"


def edit(client, source, instruction, path, quality="medium", attempts=ATTEMPTS, photo=False):
    """元の絵を直す。3:2 に広げて渡し、返った絵を元の範囲に切り戻すので、何回直しても中身が縮まない。photo は実写風か。"""
    upload, canvas, box, marked = frame._prepare_edit_image(source)
    save = functools.partial(frame._save_edit_response, canvas_size=canvas, box=box, output_path=Path(path), photo=photo or marked)
    error = ""
    for attempt in range(attempts):
        try:
            if consume_openai_image(client.images, "edit", save,
                                    model=EDIT_MODEL, image=("image.png", upload, "image/png"), prompt=instruction,
                                    size="{}x{}".format(*frame.EDIT_SIZE), quality=quality, n=1,
                                    background=generator.OPENAI_BACKGROUND):
                return True, ""
            error = "no image in response"
        except Exception as exc:
            if isinstance(exc, OSError) and exc.errno in NO_SPACE:
                return False, STORAGE_FULL
            error = image_errors.short(exc) or type(exc).__name__
            if image_errors.lasting(error):
                return False, error
        if attempt + 1 < attempts:
            time.sleep(20 * (attempt + 1) if image_errors.busy(error) else 3 + 2 * attempt)
    return False, error


def draw_map(item, path):
    """実際の国境のデータで地図を描く（画像AIは使わない）。戻り値は (できたか, 失敗の文, 断り書き)。"""
    try:
        return render_map_file(item.get("map_spec") or {}, Path(path), excerpt=item.get("excerpt", ""),
                               allowed_terms=item.get("allowed_terms") or [], no_text=bool(item.get("no_text")))
    except OSError as exc:
        if exc.errno in NO_SPACE:
            return False, STORAGE_FULL, []
        raise


def _rest(p, seconds):
    """決まった秒数を待つ。止める印が付いたら、すぐに抜ける。"""
    p._wait_or_stop(time.sleep, seconds)


def _draw_all(p, targets, settle, attempts=ATTEMPTS):
    """画像AIの絵を並べて描き、1枚終わるごとに settle(target, ok, error) を呼ぶ。

    止めた時・空きが無くなった時・画像AIが止まっている時は、まだ始めていない絵を始めずに抜ける。描いている途中の絵は、できたら残す。
    """
    client = image_client(p.openai_key)

    def one(target):
        p._stop_point()
        if store.storage_status(p.output_dir)["level"] == "full":
            return False, STORAGE_FULL  # 描いても保存できず、料金だけがかかる
        p._update_row(target["scene"], status="generating")
        return draw(client, target, p.images_dir / f"{target['index']}.png", p.openai_model, p.openai_quality, attempts,
                    wait=lambda seconds: _rest(p, seconds))

    with ThreadPoolExecutor(max_workers=effective_concurrency(p.concurrency)) as pool:
        waiting, streak = {pool.submit(one, target): target for target in targets}, 0
        try:
            for future in as_completed(list(waiting)):
                ok, error = future.result()
                settle(waiting.pop(future), ok, error)
                p._stop_if_no_room([{"error": error}])
                streak = 0 if ok else streak + (not image_errors.refused(error))
                if streak >= OUTAGE and waiting and attempts > 1:
                    raise RuntimeError(f"画像AIから{streak}枚続けて絵が返らないため、画像づくりを止めました。{image_errors.plain(error)}"
                                       "ここまでの絵と設計は残っているので、直ってから「残りの生成を再開」を押すと、足りない絵だけを作ります。")
        except BaseException:
            for future in waiting:
                future.cancel()
            for future, target in waiting.items():
                if not future.cancelled() and not future.exception():
                    settle(target, *future.result())
            raise


def run(p, options):
    """図解スタジオと同じ手順で1回分を作る。止まった回は、保存した計画の足りない所だけを続ける。"""
    p._progress(1, "原稿から図にする要所を選択中…", 2)
    check_space(p)
    if not p.openai_key:
        raise ValueError("このチャンネルの画像生成設定を確認してください。")
    plan = store.read(p.output_dir / PLAN)
    if plan is None:
        if any(p.images_dir.glob("*.png")):
            raise ValueError("既存の画像の生成設定を確認できません。")
        plan = make_plan(p, options)
        store.save(p.output_dir / PLAN, plan)
    if not _agrees(plan, options, store.channel(p.channel_id)["id"]):
        raise ValueError("保存した図解の設定が一致しません。")
    _show_title(p, plan["title"])
    rows, targets = plan["rows"], plan["targets"]
    maps = [t for t in targets if t["engine"] == "render"]
    drawn = [t for t in targets if t["engine"] == "ai"]
    p._log("diagram", f"{len(rows)}か所 → {len(targets)}枚（画像AI {len(drawn)}枚・地図 {len(maps)}枚）")
    earlier = (store.read(p.output_dir / "rows_progress.json", {}) or {}).get("rows") or []
    known = {v["filename"]: v for r in earlier for v in r.get("diagram_variants") or []}
    notes = {name: v["notes"] for name, v in known.items() if v.get("notes")}
    was = {r["no"]: r.get("error") for r in earlier}
    try:  # 完成した回の、描けなかった絵だけを描く時
        by_hand = _made_by_hand(p.output_dir, store.read(p.output_dir / BEFORE)["rows"])
    except UNREADABLE:  # はじめて作る時・止まった回の続き（前の完成の記録が無い）
        by_hand = set()
    p._rows_state = {r["no"]: dict(r) for r in rows}
    p._dump_snapshot()
    by_scene = {}
    for target in targets:
        by_scene.setdefault(target["scene"], []).append(target)
    result = {}  # 絵の番号 → 失敗の文（できた絵は空）

    def refresh(no):
        mine, found = by_scene[no], []
        for t in mine:
            if result.get(t["index"]) == "":
                name = f"{t['index']}.png"
                said = list(dict.fromkeys([*notes.get(name, []), *([picture.FALLBACK_NOTE] if t["fallback"] else [])]))
                found.append({"filename": name, "route": t["type"], "label": LABELS[t["type"]], "case": t["variant"] + 1,
                              **({"notes": said} if said else {}),
                              **({"attribution": MAP_CREDIT} if t["engine"] == "render" else {})})
        errors = [result[t["index"]] for t in mine if result.get(t["index"])]
        finished = all(t["index"] in result for t in mine)
        p._update_row(no, status="ok" if found and finished else "failed" if finished else "generating" if found else "pending",
                      filename=found[0]["filename"] if found else None, diagram_variants=found,
                      **image_errors.shortfall(found, errors))

    def tell():
        done = sum(not e for e in result.values())
        p._progress(3, f"図解を生成中（{done}/{len(targets)}枚）", 30 + 65 * done // len(targets))

    def settle(target, ok, error):
        result[target["index"]] = "" if ok else error or "画像を作れませんでした"
        refresh(target["scene"])
        tell()

    todo = []
    for target in targets:
        # 地図を描いた直後に落ちた回は、断り書き（載せなかった地名など）が記録に無い。料金のかからない地図は描き直す
        lost = target["engine"] == "render" and f"{target['index']}.png" not in known
        if not lost and p._existing_image(target["index"]):
            result[target["index"]] = ""
            refresh(target["scene"])
        elif target["engine"] == "ai" and target["scene"] in by_hand:
            result[target["index"]] = was.get(target["scene"]) or image_errors.GENERIC
            refresh(target["scene"])
        else:
            todo.append(target)
    for i, target in enumerate([t for t in todo if t["engine"] == "render"], 1):
        check_space(p)
        p._progress(3, f"実データで地図を描画中（{i}枚目）", 28)
        name = f"{target['index']}.png"
        ok, error, said = draw_map(target, p.images_dir / name)
        if said:
            notes[name] = said
        settle(target, ok, error)  # 描けない地図を、有料の絵で代用しない
        p._stop_if_no_room([{"error": error}])
    todo = [t for t in todo if t["engine"] == "ai"]
    tell()  # 1枚目ができるまで1分ほどかかる。続きから描く時に、要所を選び直しているように見せない
    _draw_all(p, todo, settle)
    # 混雑・時間切れ・通信切れで描けなかった絵だけを、ほかが終わった後にもう1回だけ描く
    again = [t for t in todo if result[t["index"]] and image_errors.brief(result[t["index"]])]
    if again and len(again) > max(p.REDO_FLOOR, len(targets) // 4):
        p._log("generator", f"描けなかった絵が {len(again)}枚と多いため、自動の描き直しは行いません", "画像AI側の不調かもしれません")
    elif again:
        p._log("generator", f"一時的な失敗で描けなかった {len(again)}枚を、もう1回だけ描き直します")
        p._progress(3, f"描けなかった {len(again)}枚を、もう1回だけ描き直しています…", 96)
        _rest(p, p.REDO_WAIT)
        _draw_all(p, again, settle, attempts=1)
    p._stop_point()
    final = [p._rows_state[r["no"]] for r in rows]
    saved = {t["index"] for t in targets if not result[t["index"]]}
    if not saved:  # 1枚も無いのに「完了」と知らせない。計画は残るので、続きから描ける
        why = Counter(image_errors.plain(error) for error in result.values()).most_common(1)[0][0]
        raise ValueError(f"画像を1枚も作れませんでした。{why}設計は残っているので、「残りの生成を再開」で続きから作れます。")
    return finish(p, options, final, title=p.title_override or plan["title"], diagram_title=plan["title"], type_providers={},
                  **_counts(targets, saved))


def _made_by_hand(folder, rows):
    """描けなかったので、素材選びで候補を作った場面。残りの絵を描く時に、同じ絵をもう一度買わない。

    request_id は、人が後から足した候補だけに付く。描き直しの途中で取り込まれた1案目を、人が作った物と見ない。
    """
    made = store.load_library(folder)["candidates"]
    return {row["no"] for row in rows if not row.get("filename")
            and any(c.get("request_id") for c in made.get(str(row["no"])) or [])}


def left_to_draw(folder):
    """完成した回に、まだ描く絵が何枚あるか。素材選びで作り直した場面は数えない。記録を読めない時は None。"""
    try:
        rows = store.read(folder / "rows_progress.json")["rows"]
        by_hand = _made_by_hand(folder, rows)
        done = {v["filename"] for row in rows for v in row.get("diagram_variants") or []}
        return sum(t["engine"] == "ai" and t["scene"] not in by_hand and f"{t['index']}.png" not in done
                   for t in store.read(folder / PLAN)["targets"])
    except UNREADABLE:
        return None


def _counts(targets, saved):
    """完成の記録に入れる枚数。saved は、できている絵の番号。"""
    drawn = [t["index"] in saved for t in targets if t["engine"] == "ai"]
    return dict(planned=len(targets), planned_ai=len(drawn), drawn=sum(drawn), ai_missing=len(drawn) - sum(drawn),
                rendered=sum(t["index"] in saved for t in targets if t["engine"] == "render"),
                simple_prompts=sum(t["fallback"] and t["index"] in saved for t in targets))


def back_to_finished(folder):
    """描けなかった絵だけを描く途中で止まった回を、完成した回に戻す。戻り値は完成の記録（当てはまらない回は None）。

    途中までに描けた絵は足し、まだの絵は「描けなかった」のまま残す。戻さないと、選び終えた回まで「未完」に落ち、
    料金をかけて描くまで、完成した物として書き出せなかった（2026-12-24）。
    """
    before, done = folder / BEFORE, folder / "manifest.json"
    if done.exists() or not before.exists():
        return None
    manifest = store.read(before)
    if not isinstance(manifest, dict) or not manifest.get("completed_at"):
        return None  # 前の記録が壊れている。止まった回のままにして、残りを描けば完成する
    try:
        targets = store.read(folder / PLAN)["targets"]
        now, rows = {r["no"]: r for r in store.read(folder / "rows_progress.json")["rows"]}, []
        for was in manifest["rows"]:
            row = now.get(was["no"], was)
            found = max(row.get("diagram_variants") or [], was.get("diagram_variants") or [], key=len)
            why = next(filter(None, (r.get(key) for r in (row, was) for key in ("variant_error", "error"))), image_errors.GENERIC)
            short = sum(t["scene"] == was["no"] for t in targets) - len(found)
            rows.append(dict(was, status="ok" if found else "failed", filename=found[0]["filename"] if found else None,
                             diagram_variants=found, **image_errors.shortfall(found, [why] * short)))
        store.save(folder / "rows_progress.json", {"rows": rows, "updated_at": store.now()}, indent=None)
        from pipeline import SentencePipeline
        p = SentencePipeline.__new__(SentencePipeline)  # 作る本体は動かさず、記録と表の書き方だけを使う
        p.__dict__.update(manifest, title_override=manifest["title"], output_dir=folder, images_dir=folder / "images")
        finish(p, manifest["diagram_options"], rows, title=manifest["title"], diagram_title=manifest["diagram_title"],
               **_counts(targets, {int(Path(v["filename"]).stem) for r in rows for v in r["diagram_variants"]}))
    except Exception as exc:  # 計画や表を読めない時も、前の完成の記録だけは戻す
        logging.warning("Could not add the new pictures to a finished job: %s", type(exc).__name__)
        os.replace(before, done)
    return store.read(done)


# ---- 1場面の作り直しと手直し（素材選びの画面から） ----

class SceneFailed(ValueError):
    """候補を作れなかった。画面にそのまま出してよい短い理由。"""


def _designs(d, no, library, source=None):
    """作り直す絵のもとになった設計。戻り値は (計画の1枚, これまでの図解の指示)。

    図解スタジオと同じく、選んだ絵と、その絵から作った版だけをたどる（2案の回で、もう一方の案の設計は混ぜない）。
    絵がまだ無い場面では、その場面の設計を全部見る。
    """
    plan = store.read(Path(d) / PLAN, {}) or {}
    mine = [t for t in plan.get("targets") or [] if str(t.get("scene")) == str(no)]
    first, family = mine[0] if mine else {}, None
    if source:
        root = store.first_version(library, no, source)
        family = {c.get("request_id") for c in library["candidates"].get(str(no), [])
                  if store.first_version(library, no, c).get("id") == root.get("id")}
        mine = [t for t in mine if _is_file(Path(d) / "images" / f"{t['index']}.png", root.get("sha256"))]
        first = mine[0] if mine else first
    found = [t["prompt"] for t in mine if t.get("type") == "diagram" and t.get("prompt")]
    notes = library.get("production_instructions") or {}
    for key, op in library.get("requests", {}).items():
        note = notes.get(key) or {}
        if (str(op.get("no")) == str(no) and op.get("status") == "completed" and op.get("kind") == "generate"
                and note.get("route") == "diagram" and (family is None or key in family)):
            found += [text for text in note.get("prompts") or [] if isinstance(text, str) and text.strip()]
    return first, found


def _is_file(path, checksum):
    try:
        return store.known_digest(path) == checksum
    except OSError:  # 描けなかった絵
        return False


def redesign(d, row, target, defaults, library, extra="", used=(), source=None):
    """1場面を、選んだ種類で設計し直す（図解スタジオの「別の種類で作り直す」と同じ頼み方）。source は、もとにする候補。"""
    points = store.read(Path(d) / POINTS, {}) or {}
    instructions = str(defaults.get("user_instructions") or "")
    if extra:
        instructions += ("\n\n" if instructions else "") + "【この1枚への指示（最優先）】\n" + extra
    if used and target != "diagram":
        instructions += "\n\n【もう1案】次の指示とは違う構図にする（内容・数字・固有名詞は変えない）。\n" + "\n".join(used)
    first, earlier = _designs(d, row["no"], library, source)
    # 抜粋・章・要点・入れてよい語は、設計に使った値をそのまま渡す（語が空だった要所では、設計の AI が補った語）
    item = dict(dict(excerpt=str(row.get("sentence") or ""), section=row.get("chapter_title") or "",
                     keypoint=row.get("keypoint") or "", allowed_terms=row.get("allowed_terms") or []),
                **{k: first[k] for k in ("excerpt", "section", "keypoint", "allowed_terms", "no_text") if k in first},
                **({"scene": first["setting"]} if first.get("setting") else {}),
                index=1, type=target, previous_diagram_prompts=[*earlier, *used][-3:])
    settings = dict(title=points.get("title") or "", user_instructions=instructions, worldview_preset=WORLDVIEW,
                    no_text_mode=bool(defaults.get("no_image_text")))
    try:
        return retype.design(item, target, settings, "")
    except retype.RetypeError as exc:
        raise SceneFailed("AIから図の設計が返りませんでした。少し待ってから、もう一度お試しください。") from exc
    except SubscriptionUnavailable as exc:
        raise SceneFailed("AI（図の設計）に届きませんでした。少し待ってから、もう一度お試しください。") from exc


def edit_text(instruction, preset=""):
    """画像AIに渡す手直しの文（図解スタジオと同じ）。"""
    return {"remove_text": edit_prompts.REMOVE_TEXT_PROMPT, "add_icons": edit_prompts.ADD_ICONS_PROMPT}.get(
        preset, instruction + edit_prompts.INSTRUCT_SUFFIX)


def _made(results):
    """できた絵の [(場所, 断り書き)] と、描けなかった絵の理由。1枚もできなければ、理由を付けて止める。"""
    good = [(path, notes) for path, ok, _, notes in results if ok]
    errors = [error for _, _, error, _ in results if error]
    if good:
        return good, errors
    if STORAGE_FULL in errors:
        raise OSError(errno.ENOSPC, STORAGE_FULL)
    raise SceneFailed(image_errors.plain(errors[0] if errors else ""))


def remake(d, row, target, defaults, library, key, output, slot, sent, extra="", count=1, source=None):
    """1場面を設計からやり直す（種類を変える・候補を足す）。

    slot は画像AIを使う間だけ取る枠（設計を待つ間は取らない）。sent には、使う指示を描く前に渡す（記録に残すため）。
    """
    if target == "map":
        item = redesign(d, row, target, defaults, library, extra, source=source)
        path = Path(output) / "map.png"
        return _made([(path, *draw_map(item, path))])
    items = []
    for _ in range(count):  # 2案の時は、1案目の指示を見せて違う構図にする
        items.append(redesign(d, row, target, defaults, library, extra, [i["prompt"] for i in items], source))
    sent([i["prompt"] for i in items])
    client, results = image_client(key), []
    model = generator.resolve_openai_image_model(defaults.get("openai_image_model"))
    for i, item in enumerate(items, 1):
        path = Path(output) / f"{i}.png"
        with slot:
            results.append((path, *draw(client, item, path, model, defaults.get("openai_quality") or "medium"), []))
    return _made(results)


def touch_up(source, defaults, key, output, slot, sent, extra="", preset="", count=1, photo=False):
    """1枚を指示（extra）どおりに直す。preset は「文字を全部消す」「各ボックスにアイコンを追加」。photo は実写風か。"""
    text = edit_text(extra, preset)
    sent([text] * count)
    client, results = image_client(key), []
    for i in range(1, count + 1):
        path = Path(output) / f"{i}.png"
        with slot:
            results.append((path, *edit(client, source, text, path, defaults.get("openai_quality") or "medium", photo=photo), []))
    return _made(results)


def remember_type(output_root, row, given, correct, job_id):
    """「この文はこの種類ではなかった」を、次の回の要所選びの例として残す。書けなくても作り直しは進める。"""
    try:
        type_feedback.record(output_root, str(row.get("sentence") or ""), given, correct, job_id)
    except OSError:
        pass
