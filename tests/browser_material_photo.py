"""Local Chrome workflow. Use disposable jobs, synthetic fixtures and a stubbed image provider."""
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from browser_material_comments import seed, store


def exercise(browser, origin, root, output, width, calls):
    name = f"photos{width}"
    seed(root, name)
    job = root / "output" / name
    before = store.load_library(job)
    start = len(calls)
    errors = []
    context = browser.new_context(viewport={"width":width, "height":844 if width < 600 else 900},
                                  service_workers="block")
    page = context.new_page()
    page.set_default_timeout(7000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    context.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).netloc == urlsplit(origin).netloc
                  else route.abort())
    try:
        page.goto(f"{origin}/materials/jobs/{name}")
        dialog = page.locator("#variant-dialog")
        first = page.locator('article[data-no="1"]')
        first.locator('[data-action="photo_edit"]').click()
        expect(dialog).to_be_visible()
        page.locator("#image-file").set_input_files(job / "images/2.png")
        expect(page.locator("#variant-preview")).to_be_visible()
        page.locator("#combine-from").select_option("1")
        page.locator("#photo-example").click()
        page.locator("#variant-submit").click()
        expect(page.locator("#photo-error")).to_contain_text("1枚選んで")
        page.locator("#combine-options button").first.click()
        expect(page.locator("#combine-options [aria-pressed=true]")).to_have_count(1)
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        dialog.evaluate("el => {el.scrollTop=0}")
        page.screenshot(path=output / f"edit-{width}.png")
        # A deliberate switch to free import must ignore all previous AI inputs.
        page.locator("#photo-modes label").first.click()
        expect(page.locator("#instruction")).to_be_hidden()
        expect(page.locator("#combine-field")).to_be_hidden()
        page.locator("#variant-submit").click()
        expect(first.locator(".candidate")).to_have_count(3)
        assert len(calls) == start
        # Start on a scene with no image. The first two candidates are the base and edited result.
        page.locator('article[data-no="3"] [data-action="compare"]').click()
        page.locator('[data-variant="photo_edit"]').click()
        expect(page.locator("#instruction")).to_have_value("")
        expect(page.locator("#combine-from")).to_have_value("")
        page.locator("#image-file").set_input_files(job / "images/1.png")
        page.locator("#combine-from").select_option("file")
        page.locator("#combine-file").set_input_files(job / "images/2.png")
        expect(page.locator("#combine-preview")).to_be_visible()
        page.locator("#instruction").fill("2枚目のイラストを右下に。")
        page.locator("#variant-submit").click()
        expect(page.locator("#review-candidate-id option:checked")).to_contain_text("組み合わせ案", timeout=12000)
        expect(page.locator("#review-reference-id option:checked")).to_contain_text("取り込んだ元画像")
        assert len(calls) == start + 1 and calls[-1] == ("2枚目のイラストを右下に。", True)
        assert store.load_library(job)["selections"] == before["selections"]
        page.locator('#preview-dialog [data-close="preview-dialog"]').click()
        # Existing candidates also support a second image from a different scene.
        first.locator('[data-action="compare"]').click()
        page.locator('[data-edit="instruct"]').click()
        page.locator("#combine-from").select_option("2")
        page.locator("#combine-options button").first.click()
        page.locator("#instruction").fill("別の場面の絵を追加")
        page.locator("#variant-submit").click()
        expect(page.locator("#review-candidate-id option:checked")).to_contain_text("組み合わせ案", timeout=12000)
        assert calls[-1] == ("別の場面の絵を追加", True)
        page.locator('[data-variant="photo_edit"]').click()
        page.locator("#image-file").set_input_files(job / "images/2.png")
        page.locator("#instruction").fill("右下に人物のイラストを描き足して")
        page.locator("#variant-submit").click()
        expect(page.locator("#review-candidate-id option:checked")).to_contain_text("写真の加工案", timeout=12000)
        expect(page.locator("#review-reference-id option:checked")).to_contain_text("取り込んだ候補")
        assert calls[-1] == ("右下に人物のイラストを描き足して", False)
        assert len(calls) == start + 3
        assert store.load_library(job)["selections"] == before["selections"]
        assert not errors, errors
        print(f"Chrome {width}px: import, instruction, file and in-job references, comparison, selection passed", flush=True)
    except Exception:
        print(errors, page.locator("body").inner_text()[-700:], flush=True)
        page.screenshot(path=output / f"error-{width}.png")
        raise
    finally:
        context.close()


def main(output):
    output.mkdir(exist_ok=True, parents=True)
    calls = []

    def generate(**kw):
        calls.append((kw["prompts"][0]["edit_instruction"], bool(kw.get("composition_reference"))))
        # A distinct, valid local response without sending any data or incurring a charge.
        path = kw["output_dir"] / "1.png"
        shutil.copyfile(kw["edit_image_path"], path)
        with path.open("ab") as fp:
            fp.write(str(len(calls)).encode())
        return [{"success":True, "filename":"1.png"}]

    with tempfile.TemporaryDirectory(prefix="photo-test-") as tmp, patch.dict(os.environ, {
            "DATA_DIR":tmp, "RENDER_SERVICE_ID":"", "CF_ACCESS_AUD":"", "APP_PASSWORD":"",
            "SECRET_KEY":"isolated-browser-fixture"}):
        import app
        from browser_material_grid import exercise_grid
        from browser_material_editing import exercise_editing
        with patch.object(app, "APP_PASSWORD", ""), patch("generator.run_parallel_generation", generate), \
             patch.object(app, "resolve_channel_keys", return_value={"openai":"test","gemini":"test","anthropic":""}):
            logging.getLogger("werkzeug").setLevel(logging.ERROR)
            server = make_server("127.0.0.1", 0, app.app, threaded=True)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel="chrome", headless=True, args=["--disable-background-networking"])
                    try:
                        for width in [1366, 390]:
                            exercise(browser, origin, Path(tmp), output, width, calls)
                        if "--regression" in sys.argv:
                            for width in [1366, 390]:
                                exercise_grid(browser, origin, Path(tmp), width)
                                exercise_editing(browser, origin, Path(tmp), width)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                worker.join()
                server.server_close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
