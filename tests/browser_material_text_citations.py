"""文字の打ち替えと出典の挿入を、手元だけの合成データと本物の Chrome で確かめる。画面の保存先を渡す。

外への通信は止め、原稿スタジオ・AI の返事は決めた値に差し替える。
"""
import io
import json
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image, ImageChops, ImageDraw, ImageFont
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import material_store as store

JOB = "20261222_100000_abcdef"
SENTENCES = ["スーパーの値段を見てみましょう。", "経済学者のフュースト氏らが、2025年に発表した研究によると、値段に反映されたのは約70%でした。",
             "対象は6万点以上の商品です。", "国税庁の統計では、平均給与は487万円でした。"]
WORKER = {"found": True, "title": "合成データ", "url": "https://genkou.apprendre.jp/p/x", "stage": "polish", "memo": [
              {"url": "https://www.nta.go.jp/a.htm", "line": "国税庁「民間給与実態統計調査」2026年"}],
          "paragraphs": [{"text": SENTENCES[0], "urls": []}, {"text": SENTENCES[1] + SENTENCES[2], "urls": ["https://doi.org/10.1234/x"]},
                         {"text": SENTENCES[3], "urls": ["https://www.nta.go.jp/a.htm"]}]}
PAPER = {"kind": "paper", "authors": [{"family": "Fuest", "given": "Clemens"}, {"family": "Neumeier", "given": "Florian"}],
         "year": "2025", "title": "The pass-through", "container": "International Tax and Public Finance", "volume": "32", "issue": "1",
         "pages": "51-97", "via": "doi"}


def answer(prompt):
    if "次の資料それぞれ" in prompt:
        return [{"id": "s2", "kind": "official", "publisher": "国税庁", "year": "2026", "title": "民間給与実態統計調査"}]
    return [{"no": 2, "ids": ["s1"]}, {"no": 3, "ids": ["s1"]}, {"no": 4, "ids": ["s2"]}]


def picture():
    image = Image.new("RGB", (1536, 864), "#fbf6ea")
    draw = ImageDraw.Draw(image)
    big, small = (ImageFont.truetype(str(ROOT / "assets/fonts/NotoSansJP-Bold.ttf"), size) for size in (76, 44))
    draw.rounded_rectangle((220, 90, 760, 230), 40, fill="#1f6f5c")
    draw.text((490, 160), "年 10万円", font=big, fill="white", anchor="mm")
    draw.rounded_rectangle((900, 90, 1420, 230), 24, outline="#c0392b", width=6, fill="white")
    draw.text((1160, 160), "税率 5%", font=big, fill="#c0392b", anchor="mm")
    draw.text((768, 780), "出典のない注記", font=small, fill="#2b2b2b", anchor="mm")
    draw.ellipse((560, 330, 980, 700), fill="#e2b04a")
    draw.rounded_rectangle((1060, 380, 1400, 500), 50, fill="#ffd95e")
    draw.text((1230, 436), "85g", font=big, fill="#2b2b2b", anchor="mm")
    return image


def seed(root):
    d = root / "output" / JOB
    (d / "images").mkdir(parents=True)
    store.save(d / "material_context.json", {"channel_id": "economy", "source_channel_id": "keizai", "title": "合成データ", "trello_url": "", "profile": {}})
    store.save(d / "job.json", {"status": "completed", "channel_id": "keizai"})
    store.save(d / "rows_progress.json", {"rows": [{"no": i, "chapter_index": 1, "sentence": s, "display": "image", "status": "ok"} for i, s in enumerate(SENTENCES, 1)]})
    lib = store.load_library(d)
    picture().save(d / "images" / "1.png")
    for no in (1, 2):
        candidate = store.snapshot(d, lib, no, d / "images" / "1.png", "最初の候補")
        lib["selections"][str(no)] = candidate["id"]
        lib["edit_notes"][candidate["id"]] = "ゆっくり表示"
    store.commit_library(d, lib, "fixture")
    return d


def drag(page, box):
    """画像の座標で囲む。"""
    area = page.locator("#text-overlay").bounding_box()
    x = [area["x"] + v * area["width"] / 1536 for v in (box[0], box[2])]
    y = [area["y"] + v * area["height"] / 864 for v in (box[1], box[3])]
    page.mouse.move(x[0], y[0]); page.mouse.down(); page.mouse.move(x[1], y[1], steps=4); page.mouse.up()


def text_swap(page, d, output, width):
    scene = page.locator('.scene[data-no="1"]')
    scene.get_by_role("button", name="文字を直す").first.click()
    expect(page.locator("#text-guide")).to_be_visible()
    page.wait_for_function("document.querySelector('#text-canvas').width === 1536")
    drag(page, (250, 100, 730, 220))
    expect(page.locator("#text-warning")).to_be_hidden()
    page.locator("#text-value").fill("年 18万円")
    drag(page, (880, 70, 1440, 250))  # 枠線の外まで囲んでも、枠は残る
    page.locator("#text-value").fill("税率 0%")
    drag(page, (1130, 384, 1330, 496))  # 下へ出る字（g）も、元と同じ高さ・同じ位置に入る
    page.locator("#text-value").fill("80g")
    drag(page, (560, 740, 980, 820))
    page.locator('[data-text-mode="erase"]').click()
    page.screenshot(path=output / f"text-{width}.png")
    expect(page.locator("#text-save-adopt")).to_have_text("保存して差し替える")
    page.locator("#text-save-adopt").click()
    expect(page.locator("#text-dialog")).to_be_hidden()
    lib = store.load_library(d)
    chosen = store.candidate(lib, 1, lib["selections"]["1"])
    assert chosen["label"] == "文字を直した案" and lib["edit_notes"][chosen["id"]] == "ゆっくり表示", chosen
    with Image.open(d / chosen["filename"]) if (d / chosen["filename"]).exists() else Image.open(store.candidate_path(d, chosen)) as made:
        made = made.convert("RGB")
        made.save(output / f"text-result-{width}.png")
        original = picture()
        box = ImageChops.difference(original, made).getbbox()
        assert made.size == original.size and box
        before, after = (image.crop((1070, 382, 1390, 498)).convert("L").point(lambda v: 255 if v < 110 else 0).getbbox() for image in (original, made))
        assert abs(before[1] - after[1]) <= 3 and abs(before[3] - after[3]) <= 3, (before, after)
        for area in ((560, 330, 981, 701), (900, 90, 1420, 100), (0, 240, 1536, 330), (0, 0, 215, 864)):
            assert ImageChops.difference(original.crop(area), made.crop(area)).getbbox() is None, area
        assert made.crop((640, 745, 900, 815)).getcolors() == [(260 * 70, (251, 246, 234))], "消した文字の跡が残っている"


def cite(page, d, output, width):
    expect(page.locator("#citation-summary")).to_contain_text("未記入 2か所", timeout=20000)
    page.locator('.scene[data-no="2"]').get_by_role("button", name="出典を入れる").click()
    dialog = page.locator("#citation-dialog")
    expect(dialog.locator('[data-pick="s1"]')).to_be_checked()
    expect(dialog).to_contain_text("Clemens Fuest・Florian Neumeier（2025）「The pass-through」International Tax and Public Finance、32巻1号、51-97ページ")
    page.screenshot(path=output / f"cite-{width}.png")
    page.locator("#citation-insert").click()
    expect(dialog).to_be_hidden()
    note = page.locator('.scene[data-no="2"] .edit-note-input').first
    expect(note).to_have_value("ゆっくり表示\n出典：Fuest・Neumeier（2025、International Tax and Public Finance）\n概要欄：Clemens Fuest・Florian Neumeier（2025）「The pass-through」International Tax and Public Finance、32巻1号、51-97ページ")
    # まとめて：残りは国税庁だけが選ばれている
    page.locator("#citation-bulk").click()
    expect(dialog.locator("li.is-done")).to_have_count(1)
    expect(page.locator("#citation-insert")).to_have_text("1場面に足す")
    page.screenshot(path=output / f"cite-bulk-{width}.png")
    page.locator("#citation-insert").click()
    expect(dialog).to_be_hidden()
    lib = store.load_library(d)
    assert lib["scene_edit_notes"]["4"] == "出典：国税庁（2026）\n概要欄：国税庁（2026）「民間給与実態統計調査」", lib["scene_edit_notes"]
    expect(page.locator("#citation-copy")).to_have_text("概要欄の出典をコピー（2件）")
    # 採用を解除しても、出典は場面の欄へ移る
    page.locator('.scene[data-no="2"] [data-action="clear"]').first.click()
    expect(page.locator("#scene-note-2")).to_have_value("出典：Fuest・Neumeier（2025、International Tax and Public Finance）\n概要欄：Clemens Fuest・Florian Neumeier（2025）「The pass-through」International Tax and Public Finance、32巻1号、51-97ページ")


def main(output):
    output.mkdir(parents=True, exist_ok=True)
    for width in (1366, 390):
        with tempfile.TemporaryDirectory(prefix="studio-text-browser-", ignore_cleanup_errors=True) as tmp:
            with patch.dict(os.environ, {"DATA_DIR": tmp, "APP_PASSWORD": "", "CF_ACCESS_AUD": "", "RENDER_SERVICE_ID": "", "SECRET_KEY": "isolated-browser-fixture"}):
                import app
                import cloudflare_access
                import material_citations
                import trello_source
                root = Path(tmp)
                d = seed(root)
                errors = []
                with patch.object(cloudflare_access, "verified_email", lambda headers: "synthetic@example.com"), \
                     patch.object(app, "APP_PASSWORD", ""), patch.object(app, "OUTPUT_ROOT", root / "output", create=True), \
                     patch.object(app, "OUTPUT_DIR", root / "output"), \
                     patch.object(trello_source, "_request", lambda *a, **k: json.loads(json.dumps(WORKER))), \
                     patch.object(material_citations, "crossref", lambda doi, **k: dict(PAPER) if doi else None), \
                     patch.object(material_citations, "read_source", lambda url: {"meta": {"title": ["民間給与実態統計調査"]}, "text": "国税庁 2026年"}), \
                     patch.object(material_citations, "_ask", answer):
                    logging.getLogger("werkzeug").setLevel(logging.ERROR)
                    server = make_server("127.0.0.1", 0, app.app, threaded=True)
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    origin = f"http://127.0.0.1:{server.server_port}"
                    try:
                        with sync_playwright() as playwright:
                            browser = playwright.chromium.launch(channel="chrome", headless=True, args=["--disable-background-networking"])
                            page = browser.new_context(viewport={"width": width, "height": 860}, service_workers="block").new_page()
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).netloc == urlsplit(origin).netloc or
                                       route.request.url.startswith(("blob:", "data:")) else route.abort())
                            page.goto(f"{origin}/materials/jobs/{JOB}")
                            expect(page.locator(".scene")).to_have_count(4)
                            cite(page, d, output, width)
                            text_swap(page, d, output, width)
                            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "横にはみ出している"
                            browser.close()
                    finally:
                        server.shutdown(); worker.join(); server.server_close()
                assert not errors, errors
        print("ok", width)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
