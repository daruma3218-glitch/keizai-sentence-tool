"""まとめて作る・失敗した候補の再依頼・最初の版からの直し・入れ替え中の保存待ち・ほかの人と重なった時の選び方・
途中で止まった回の案内を、本物の Chrome で確かめる（2026-12-23）。

偽のデータと偽の生成だけを使い、外部へは何も送らない。
python -X utf8 tests/browser_material_batch.py <画面確認の出力先>
"""
import logging
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import offline  # noqa: F401  本物の AI と Chatwork を止める
import material_store as store

SENTENCES = ["仕入れた商品が店頭に届きます。", "価格の変化を図で比べます。", "家計の負担は、食費から先に増えました。",
             "一方で、給料はどうだったのでしょうか。", "前の画像を続けます。", "ここからは、会社の側の事情を見ていきます。"]


def picture(path, shade):
    with Image.new("RGB", (640, 360), "#e9f1ec") as image:
        draw = ImageDraw.Draw(image)
        for i, height in enumerate((90, 150, 210)):
            draw.rounded_rectangle((150 + i * 120, 300 - height, 230 + i * 120, 300), radius=8, fill=(40 + shade * 23 % 200, 110, 90 + i * 30))
        draw.line((110, 302, 540, 302), fill="#546661", width=4)
        image.save(path)


def seed(root, job, channel="roshia"):
    d = root / "output" / job
    (d / "images").mkdir(parents=True)
    rows = [{"no": n, "chapter_index": 1, "chapter_title": "暮らしの値段", "sentence": text, "route": "skip" if n in (3, 4, 6) else "illustration",
             "display": "hold" if n == 5 else "none" if n in (3, 4, 6) else "image", "status": "ok"} for n, text in enumerate(SENTENCES, 1)]
    store.save(d / "material_context.json", {"source_channel_id": channel, "title": "合成データ｜暮らしの値段", "profile": {}})
    store.save(d / "job.json", {"status": "completed", "channel_id": channel})
    store.save(d / "rows_progress.json", {"rows": rows})
    lib = store.load_library(d)
    for no in (1, 2):
        path = d / "images" / f"{no}.png"
        picture(path, no)
        store.snapshot(d, lib, no, path, "最初の候補")
    store.commit_library(d, lib, "fixture")
    return d


class Screen:
    """1つの幅の画面。オフラインにする・画像に残す・閉じて開き直す。"""

    def __init__(self, browser, origin, root, output, width, part):
        self.origin, self.output, self.width, self.part = origin, output, width, part
        self.job, self.errors = seed(root, f"{part}{width}"), []
        self.offline = self.old_page = False  # old_page：外の見た目の部品（CDN）を読む前からの画面。読み込みは止めるが、失敗には数えない
        self.context = browser.new_context(viewport={"width": width, "height": 900 if width > 700 else 844}, service_workers="block")
        self.context.route("**/*", self.local_only)
        self.open()

    def local_only(self, route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc != urlsplit(self.origin).netloc:
            if not self.old_page:
                self.errors.append(parsed.hostname)
            return route.abort()
        if self.offline and route.request.method == "POST":
            return route.fulfill(status=503, json={"ok": False, "code": "deployment_pending", "error": "入れ替えています"})
        return route.continue_()

    def open(self):
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(f"{self.origin}/materials/jobs/{self.job.name}")
        expect(self.page.locator("#rows .scene").first).to_be_visible()
        return self.page

    def reopen(self):
        self.page.close()
        return self.open()

    def shot(self, name):
        self.page.screenshot(path=self.output / f"{name}-{self.width}.png")

    def finish(self):
        # 横にはみ出さない・スクリプトの失敗が無い
        assert self.page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert not self.errors, self.errors


def exercise_batch(screen, state):
    """まとめて作る・失敗した場面の再依頼・最初の版からの直し・入れ替え中の保存待ち。"""
    page, job, shot = screen.page, screen.job, screen.shot
    status = lambda no: page.locator(f'article[data-no="{no}"] .scene-operation')
    empty = page.locator('[data-filter="empty"]')
    expect(empty).to_have_text("絵がまだ無い 3")
    expect(page.locator("#batch-bar")).to_be_hidden()
    empty.click()
    expect(page.locator(".batch-pick")).to_have_count(3)
    expect(page.locator("#batch-start")).to_be_disabled()
    page.locator("#batch-all").click()
    expect(page.locator("#batch-state")).to_have_text("3場面を選びました。")
    shot("1-pick")
    # 種類は「場面に合わせる」のまま。場面4だけ1回目は断られる
    state["fail"] = {4: ["safety blocked: person"]}
    page.locator("#batch-start").click()
    expect(page.locator("#batch-confirm")).to_have_text("3場面を作る（画像3枚分）")
    shot("2-confirm")
    page.locator("#batch-confirm").click()
    expect(page.locator("#batch-state")).to_contain_text("作成中 2・残り 1")
    shot("3-running")
    expect(page.locator("#batch-state")).to_contain_text("2場面できました。作れなかった場面：4", timeout=15000)
    assert state["peak"] <= 2, state
    assert {call["type"] for call in state["calls"]} == {"illustration"}, "この回で一番多い種類で作る"
    expect(status(4)).to_contain_text("安全の決まり")
    shot("4-finished")

    # できた2場面だけを、続けて採用できる
    page.locator("#batch-review").click()
    expect(page.locator("#preview-dialog")).to_be_visible()
    expect(page.locator("#review-sentence")).to_have_text(SENTENCES[2])
    expect(page.locator("#review-position")).to_have_text("1 / 2 場面")
    with page.expect_response(lambda r: r.url.endswith("/selection") and r.ok):
        page.locator("#review-adopt-next").click()
    expect(page.locator("#review-sentence")).to_have_text(SENTENCES[5])
    with page.expect_response(lambda r: r.url.endswith("/selection") and r.ok):
        page.locator("#review-adopt-next").click()
    page.keyboard.press("Escape")
    lib = store.load_library(job)
    assert set(lib["selections"]) == {"3", "6"}, lib["selections"]
    page.locator("#batch-close").click()

    # 失敗した場面を、開き直した後でも同じ内容で頼み直せる
    page.reload()
    page.locator('[data-filter="empty"]').click()
    expect(status(4)).to_contain_text("安全の決まり")
    page.locator('article[data-no="4"] .scene-again [data-action="retry"]').click()
    expect(page.locator('[data-filter="empty"]')).to_have_text("絵がまだ無い 0", timeout=15000)
    page.locator('[data-filter="all"]').click()
    expect(page.locator('article[data-no="4"] .candidate')).to_have_count(1, timeout=15000)

    # 直しを重ねた候補は、最初の版からまとめて直せる
    def edit(text, first=False):
        before = page.locator('article[data-no="1"] .candidate').count()
        page.locator('article[data-no="1"] .candidate').first.locator('[data-action="preview"]').first.click()
        page.locator('#review-image-actions [data-edit="instruct"]').click()
        page.locator("#instruction").fill(text)
        box = page.locator("#edit-first")
        if first:
            box.check()
            shot("5-first-version")
        page.locator("#variant-submit").click()
        page.keyboard.press("Escape")
        expect(page.locator('article[data-no="1"] .candidate')).to_have_count(before + 1, timeout=15000)

    edit("矢印を消す")
    expect(page.locator("#edit-first-field")).to_be_hidden()
    edit("棒を太くする")
    edit("背景を明るくする", first=True)
    merged = state["calls"][-1]["instruction"]
    assert all(step in merged for step in ("矢印を消す", "棒を太くする", "背景を明るくする")), merged

    # 指示を書いて送った後に失敗したら、打った文が入った状態で開き直せる
    state["fail"] = {1: ["timeout (> 200s)"]}
    page.locator('article[data-no="1"] .candidate').first.locator('[data-action="preview"]').first.click()
    page.locator('#review-image-actions [data-edit="instruct"]').click()
    page.locator("#instruction").fill("文字を大きくする")
    page.locator("#variant-submit").click()
    expect(page.locator("#review-operation")).to_contain_text("時間内に届きませんでした", timeout=15000)
    shot("6-failed-in-review")
    page.locator('#review-again [data-action="retry"]').click()
    expect(page.locator("#instruction")).to_have_value("文字を大きくする")
    page.locator('[data-close="variant-dialog"]').first.click()
    page.keyboard.press("Escape")

    # 入れ替え中：採用は待ち行列に入り、つながったら順番どおりに保存される
    screen.offline = True
    page.locator('article[data-no="2"] .candidate [data-action="select"]').first.click()
    expect(page.locator("#update-state")).to_contain_text("1件は保存待ちです")
    page.locator('article[data-no="1"] .candidate [data-action="select"]').first.click()
    expect(page.locator("#update-state")).to_contain_text("2件は保存待ちです")
    page.evaluate("scrollTo(0, 0)")
    shot("7-waiting")
    screen.offline = False
    expect(page.locator("#update-state")).to_be_hidden(timeout=25000)
    lib = store.load_library(job)
    assert {"1", "2"} <= set(lib["selections"]), lib["selections"]


def exercise_waiting(screen, state):
    """入れ替え中・ほかの人と重なった時・再起動で止まった時に、書いた物と採用が消えない。"""
    page, job, shot = screen.page, screen.job, screen.shot
    # 場面1と6に、採用した画像と候補を用意しておく
    lib = store.load_library(job)
    first = lib["candidates"]["1"][0]["id"]
    picture(job / "images" / "6.png", 6)
    store.snapshot(job, lib, 6, job / "images" / "6.png", "最初の候補")
    store.commit_library(job, lib, "fixture")
    lib = store.load_library(job)
    store.selection_change(job, {"revision": lib["revision"], "selection_revision": lib["selection_revision"], "no": "1", "action": "select", "candidate_id": first})
    page = screen.reopen()

    # 入れ替え中に画面を閉じても、開き直せば続きが保存される
    def choose_while_away(no, action):
        screen.offline = True
        page.locator(f'article[data-no="{no}"] .display-options [data-action="{action}"]').click()
        expect(page.locator("#update-state")).to_contain_text("閉じても、同じブラウザーで開き直せば続きを保存します")

    def other_person(body, change=store.selection_change):
        lib = store.load_library(job)
        change(job, {"revision": lib["revision"], "selection_revision": lib["selection_revision"], **body})

    choose_while_away(6, "none")
    screen.offline = False
    page = screen.reopen()
    expect(page.locator("#notice")).to_contain_text("待っていた変更 1件を保存しました")
    assert store.load_library(job)["display"]["6"] == "none"

    # 待っている間に、ほかの人が同じ場面を変えた：上書きせずに見せて、選んでもらう。決めるまで書き出さない
    choose_while_away(3, "hold")
    other_person({"no": "3", "action": "flag", "note": "数字を確認"})
    screen.offline = False
    page = screen.reopen()
    unsaved = page.locator("#unsaved-changes")
    expect(unsaved).to_contain_text("場面 3：「前の素材を継続」")
    assert store.load_library(job)["display"].get("3") != "hold"
    shot("8-unsaved")
    notice, buttons = page.locator("#notice").bounding_box(), unsaved.locator(".actions").bounding_box()
    assert not notice or notice["y"] + notice["height"] <= buttons["y"], (notice, buttons)
    page.locator("#download").click()
    expect(page.locator("#notice")).to_contain_text("保存するかやめるかを選んでください")
    expect(page.locator("#export-dialog")).to_be_hidden()
    with page.expect_response(lambda r: r.url.endswith("/selection") and r.ok):
        unsaved.locator('[data-unsaved="save"]').click()
    expect(unsaved).to_be_hidden()
    lib = store.load_library(job)
    assert lib["display"]["3"] == "hold" and lib["flags"]["3"] == "数字を確認", lib["display"]

    # 編集への指示が、書いている間にほかの人の文と重なった：両方の文を並べて、両方を残せる
    chosen = store.load_library(job)["selections"]["1"]
    note = page.locator(f'textarea[data-note-for="{chosen}"]').first
    note.fill("棒グラフは左から順に出す")
    other_person({"no": "1", "candidate_id": chosen, "note": "背景は少し暗く"}, store.edit_note_change)
    note.blur()
    expect(unsaved).to_contain_text("自分の文")
    expect(unsaved).to_contain_text("背景は少し暗く")
    expect(page.locator(f'.note-field:has(textarea[data-note-for="{chosen}"]) .note-state').first).to_contain_text("「保存できなかった変更」で選んでください")
    shot("9-note-conflict")
    unsaved.locator('[data-unsaved="both"]').click()
    expect(unsaved).to_be_hidden()
    expect(note).to_have_value("背景は少し暗く\n棒グラフは左から順に出す")
    page.wait_for_function("!localStorage.getItem('material.notes.v1.' + window.materialJobId)")
    assert store.load_library(job)["edit_notes"][chosen] == "背景は少し暗く\n棒グラフは左から順に出す"

    # 書きかけの依頼は、開き直しても残る
    page.locator('article[data-no="2"] [data-action="generate"]').click()
    page.locator("#instruction").fill("店の人を大きく")
    page.locator('[data-close="variant-dialog"]').first.click()
    page.wait_for_function("localStorage.getItem('material.drafts.v1.' + window.materialJobId)?.includes('店の人を大きく')")
    page = screen.reopen()
    page.locator('article[data-no="2"] [data-action="generate"]').click()
    expect(page.locator("#instruction")).to_have_value("店の人を大きく")
    page.locator('[data-close="variant-dialog"]').first.click()

    # 再起動で止まった回：まとめて作らずに「再開」へ案内する。進捗の画面は、自動で続きが始まるのを待って動き出す
    (job / "manuscript.txt").write_text("合成データの原稿です。", encoding="utf-8")
    stopped = {"status": "interrupted", "recovery_reason": "worker_restarted", "recovery_previous_status": "running",
               "message": "サーバーの再起動で中断しました。", "recovery_last_update": datetime.now().isoformat(), "updated_at": datetime.now().isoformat()}
    import app
    app._set_job_state(job.name, **stopped)
    lib = store.load_library(job)
    lib["candidates"].pop("6", None)
    store.commit_library(job, lib, "fixture")
    page = screen.reopen()
    page.locator('[data-filter="empty"]').click()
    expect(page.locator("#batch-state")).to_contain_text("この回は途中で止まっています")
    expect(page.locator("#batch-picking")).to_be_hidden()
    shot("10-stopped")
    screen.old_page = True
    with page.expect_navigation():
        page.locator("#batch-resume").click()
    expect(page.locator("#progress-next-action")).to_contain_text("続きを自動で始めます")
    shot("11-progress-soon")
    app._set_job_state(job.name, restart_followed_up="2026-12-23T00:00:00")
    page.reload()
    expect(page.locator("#progress-next-action")).to_contain_text("「残りの生成を再開」で続きを作れます")
    app._set_job_state(job.name, status="running", message="生成中")
    expect(page.locator("#progress-next-action")).to_contain_text("素材を生成しています", timeout=20000)
    screen.errors.clear()  # 外の見た目の部品が無いことで出る失敗は、この画面だけ数えない
    screen.reopen()
    screen.old_page = False


PARTS = {"batch": exercise_batch, "waiting": exercise_waiting}


def main(output):
    output.mkdir(parents=True, exist_ok=True)

    def serve(part, width):
        """部分と幅ごとに別のプロセスで動かす（親は4つを同時に走らせる）。"""
        state = {"fail": {}, "calls": [], "busy": 0, "peak": 0}
        lock = threading.Lock()

        def generate(**kw):
            prompt = kw["prompts"][0]
            no = int(re.match(r"\d+", str(prompt["index"])).group())
            with lock:
                state["busy"] += 1
                state["peak"] = max(state["peak"], state["busy"])
                state["calls"].append({"type": prompt.get("type"), "instruction": prompt.get("edit_instruction") or ""})
                shade = len(state["calls"])
            time.sleep(0.8)
            with lock:
                state["busy"] -= 1
                scene = 4 if "給料" in str(prompt.get("excerpt", "")) else 1 if "店頭" in str(prompt.get("excerpt", "")) else no
                errors = state["fail"].get(scene) or []
                error = errors.pop(0) if errors else ""
            if error:
                return [{"success": False, "filename": None, "error": error}]
            picture(kw["output_dir"] / "1.png", shade + 3)
            return [{"success": True, "filename": "1.png"}]

        with tempfile.TemporaryDirectory(prefix="batch-test-") as tmp, patch.dict(os.environ, {
                "DATA_DIR": tmp, "RENDER_SERVICE_ID": "", "CF_ACCESS_AUD": "", "APP_PASSWORD": "",
                "SECRET_KEY": "isolated-browser-fixture", "CHATWORK_BOT_API_TOKEN": "", "CHATWORK_API_TOKEN": ""}):
            import app
            with patch.object(app, "APP_PASSWORD", ""), patch("generator.run_parallel_generation", generate), \
                 patch.object(app, "resolve_channel_keys", return_value={"openai": "test", "gemini": "test", "anthropic": ""}):
                logging.getLogger("werkzeug").setLevel(logging.ERROR)
                server = make_server("127.0.0.1", 0, app.app, threaded=True)
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(channel="chrome", headless=True, args=["--disable-background-networking"])
                        screen = Screen(browser, f"http://127.0.0.1:{server.server_port}", Path(tmp), output, width, part)
                        try:
                            PARTS[part](screen, state)
                            screen.finish()
                            print(f"Chrome {width}px：{PARTS[part].__doc__.strip()}", flush=True)
                        except Exception:
                            print(screen.errors, screen.page.locator("body").inner_text()[-900:], flush=True)
                            screen.shot(f"error-{part}")
                            raise
                        finally:
                            browser.close()
                finally:
                    server.shutdown()
                    worker.join()
                    server.server_close()

    if len(sys.argv) > 2:
        serve(sys.argv[2], int(sys.argv[3]))
        return
    import subprocess
    runs = [subprocess.Popen([sys.executable, "-X", "utf8", __file__, str(output), part, str(width)]) for part in PARTS for width in (1366, 390)]
    if any([run.wait() for run in runs]):
        raise SystemExit(1)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
