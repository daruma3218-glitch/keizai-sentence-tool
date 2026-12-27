"""グリッドの一覧と章ごとのページ（2026-12-09 三者MTG）を、合成データの Chrome で確かめる。

- 「グリッド」で大きな絵と原稿が並び、絵を押すと「大きく比較・採用」が開いて前後の場面へ移れる
- 採用中の画像がグリッドの絵になる。切り替えはこのブラウザに残り、「センテンスごと」に戻せる
- 章の札で章を切り替え、一覧の下の「次の章」で次の章へ進める
外へは送らない（同じ住所の画面、採用の保存、合成データのZIP書き出しだけを通す）。
"""
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import expect

import material_store as store


def seed_chapters(root, job):
    d = root / "output" / job
    (d / "images").mkdir(parents=True)
    rows = [{"no": i, "chapter_index": 1 if i <= 3 else 2, "chapter_title": "物価のしくみ" if i <= 3 else "これからの暮らし",
             "sentence": f"場面{i}の原稿です。", "display": "image", "status": "ok", "filename": f"{i}.png"}
            for i in range(1, 7)]
    store.save(d / "material_context.json", {"source_channel_id": "keizai", "title": "合成データ｜グリッド", "profile": {}})
    store.save(d / "job.json", {"status": "completed", "channel_id": "keizai"})
    store.save(d / "rows_progress.json", {"rows": rows})
    lib = store.load_library(d)
    for i in range(1, 7):
        for n in range(2):
            path = d / "images" / f"{i}-{n}.png"
            im = Image.new("RGB", (64, 36), (40 * i % 255, 90 + 60 * n, 150))
            ImageDraw.Draw(im).rectangle((2, 2, 18, 33), fill=(20, 30, 60))  # 左右で形が違う（反転で別の画像になる）
            im.save(path)
            store.snapshot(d, lib, i, path, f"候補{n + 1}")
    first = lib["candidates"]["1"][0]
    lib["selections"]["1"] = first["id"]
    store.commit_library(d, lib, "fixture")
    return d, first["id"]


def exercise_grid(browser, origin, root, width):
    job = f"grid{width}"
    _, adopted = seed_chapters(root, job)
    errors = []
    context = browser.new_context(viewport={"width": width, "height": 900}, service_workers="block")
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local_only(route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc == urlsplit(origin).netloc and (route.request.method == "GET" or parsed.path.endswith(("/sync", "/selection", "/variant", "/export"))):
            return route.continue_()
        if parsed.netloc == urlsplit(origin).netloc:
            errors.append(parsed.path)  # 同じサーバーへの想定外の送信（生成・保存）は誤り
        route.abort()  # 外（文字やCSSの配信など）へは出さない

    context.route("**/*", local_only)
    try:
        page.goto(f"{origin}/materials/jobs/{job}")
        expect(page.locator("#rows .candidate-strip")).to_have_count(6)
        # 一覧の主ボタンと矢印も絞り込み通り。0件で別の場面へ飛ばない。
        start = page.locator("#review-next")
        page.locator('[data-filter="selected"]').click()
        expect(start).to_have_text("採用済みを見る")
        expect(page.locator("#download")).to_have_text("途中版ZIP")
        start.click()
        expect(page.locator("#review-sentence")).to_have_text("場面1の原稿です。")
        expect(page.locator("#review-position")).to_have_text("1 / 1 場面")
        expect(page.locator("#review-next-scene")).to_be_disabled()
        expect(page.locator("#review-skip")).to_be_hidden()
        page.keyboard.press("Escape")
        page.locator('[data-filter="flagged"]').click()
        expect(start).to_be_disabled()
        expect(page.locator("#clear-view.next-reset")).to_be_visible()
        expect(page.locator("#rows .scene")).to_have_count(0)
        page.locator('[data-filter="pending"]').click()
        start.click()
        expect(page.locator("#review-sentence")).to_have_text("場面2の原稿です。")
        expect(page.locator("#review-position")).to_have_text("1 / 5 場面")
        directions = page.locator("#review-scene-directions")
        expect(page.locator("#review-scene-input")).to_be_hidden()
        directions.locator("summary").click()
        expect(page.locator("#review-scene-input")).to_be_visible()
        directions.locator("summary").click()
        page.keyboard.press("Escape")
        page.locator("#clear-view").click()
        expect(page.locator("#clear-view")).to_be_hidden()
        page.locator('[data-layout="grid"]').click()
        cards = page.locator("#rows.grid-layout .grid-scene")
        expect(cards).to_have_count(6)
        expect(page.locator("#rows .candidate-strip")).to_have_count(0)
        # 採用中の画像が場面1の絵。採用していない場面は一番新しい候補。
        first = cards.nth(0).locator(".grid-image")
        assert first.get_attribute("data-candidate") == adopted
        latest = store.load_library(root / "output" / job)["candidates"]["2"][-1]["id"]
        assert cards.nth(1).locator(".grid-image").get_attribute("data-candidate") == latest
        expect(cards.nth(1).locator(".sentence")).to_have_text("場面2の原稿です。")
        # 押すと「大きく比較・採用」。前後の場面へ移れる。
        cards.nth(1).locator(".grid-image").click()
        dialog = page.locator("#preview-dialog")
        expect(dialog).to_be_visible()
        expect(page.locator("#review-sentence")).to_have_text("場面2の原稿です。")
        # 見ている1枚を保存できる（名前は場面と候補の番号）
        save = page.locator("#review-download")
        expect(save).to_be_visible()
        assert save.get_attribute("download") == "場面002_候補2.png"
        assert save.get_attribute("href") == f"/materials/asset/{job}/{latest}"
        assert page.request.get(origin + save.get_attribute("href")).ok
        # ← → キーで前後の場面へ（開いた直後の候補の選択欄でも）。↑↓ は候補の切り替えのまま。
        expect(page.locator("#review-candidate-id")).to_be_focused()
        page.keyboard.press("ArrowRight")
        expect(page.locator("#review-sentence")).to_have_text("場面3の原稿です。")
        page.keyboard.press("ArrowLeft")
        expect(page.locator("#review-sentence")).to_have_text("場面2の原稿です。")
        # 拡大画面から直す・候補を足す（全チャンネル）。できた候補が拡大画面に出て、元の候補は比較側へ。
        # 直す・種類を変えて作り直す（2026-12-09 から全チャンネル。この試験の案件はカラクリ）
        actions = page.locator("#review-image-actions")
        for name in ("指示して直す", "文字を全部消す", "各ボックスにアイコンを追加", "イラスト", "地図"):
            expect(actions.get_by_role("button", name=name)).to_be_visible()
        tools = page.locator("#review-scene-tools")
        expect(tools.get_by_role("button", name="候補を生成")).to_be_visible()
        actions.get_by_role("button", name="指示して直す").click()
        expect(page.locator("#variant-dialog")).to_be_visible()
        expect(page.locator("#instruction")).to_be_visible()
        page.locator("#variant-dialog [data-close]").first.click()
        before = page.locator("#review-candidate-id option:checked").text_content().split(" · ")[0]
        with page.expect_response(lambda r: r.url.endswith("/variant") and r.ok):
            actions.get_by_role("button", name="左右反転").click()
        expect(page.locator("#review-candidate-id option:checked")).to_contain_text("左右反転")
        expect(page.locator("#review-reference-id option:checked")).to_contain_text(before)
        # 頼んだボタンは押した時に押せなくなり、カーソルが拡大画面の外へ外れる。そのままでも ← → で移れる。
        assert page.evaluate("document.activeElement === document.body")
        page.keyboard.press("ArrowRight")
        expect(page.locator("#review-sentence")).to_have_text("場面3の原稿です。")
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press("ArrowLeft")
        expect(page.locator("#review-sentence")).to_have_text("場面2の原稿です。")
        tools.get_by_role("button", name="別の場面の画像を使う").click()
        expect(page.locator("#reuse-field")).to_be_visible()
        # 上に別の窓が開いている間は、下の場面を動かさない。
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press("ArrowRight")
        expect(page.locator("#review-sentence")).to_have_text("場面2の原稿です。")
        with page.expect_response(lambda r: r.url.endswith("/variant") and r.ok):
            page.locator("#variant-submit").click()
        expect(page.locator("#review-candidate-id option:checked")).to_contain_text("場面1の画像")
        expect(page.locator("#preview-dialog")).to_be_visible()
        page.locator("#review-next-scene").click()
        expect(page.locator("#review-sentence")).to_have_text("場面3の原稿です。")
        page.locator("#review-more summary").click()
        with page.expect_response(lambda r: r.url.endswith("/selection") and r.ok):
            page.locator("#review-adopt").click()
        dialog.locator('[data-close="preview-dialog"]').click()
        expect(cards.nth(2)).to_be_focused()
        expect(cards.nth(2).locator(".selection-state")).to_contain_text("採用")
        # 章の札：章2だけを表示し、前の章へ戻れる
        tabs = page.locator("#chapter-tabs button")
        expect(tabs).to_have_count(3)
        tabs.nth(2).click()
        expect(cards).to_have_count(3)
        expect(cards.nth(0).locator(".sentence")).to_have_text("場面4の原稿です。")
        pager = page.locator("#chapter-pager")
        expect(pager.get_by_role("button")).to_have_text("← 物価のしくみ")
        pager.get_by_role("button").click()
        expect(cards).to_have_count(3)
        # 切り替えた後、章の札が上の固定欄に隠れていない
        bar = page.evaluate("document.querySelector('.selection-toolbar').getBoundingClientRect().bottom")
        assert page.evaluate("document.getElementById('chapter-tabs').getBoundingClientRect().top") >= bar - 1
        expect(cards.nth(0).locator(".sentence")).to_have_text("場面1の原稿です。")
        expect(pager.get_by_role("button")).to_have_text("これからの暮らし →")
        # 切り替えは覚える。開き直してもグリッド。センテンスごとに戻せる。
        page.reload()
        expect(page.locator("#rows.grid-layout .grid-scene")).not_to_have_count(0)
        page.locator('[data-layout="list"]').click()
        expect(page.locator("#rows .candidate-strip")).not_to_have_count(0)
        overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert overflow <= 1, f"横にはみ出し {overflow}px"
        # 原稿入力の「画像の指示」：このブラウザで前回使った指示を、チャンネルごとに入れ直せる
        page.goto(f"{origin}/?channel_id=keizai")
        expect(page.locator("#channelSelect")).to_be_hidden()
        expect(page.locator("#currentChannel")).to_have_text("日本カラクリ経済学")
        expect(page.locator('label[for="manuscriptText"]')).to_contain_text("① 原稿を入れる")
        expect(page.locator("#submitText")).to_have_text("② 素材をまとめて作る")
        assert page.locator("#uploadForm").evaluate("f => new FormData(f).get('channel_id')") == "keizai"
        field, restore = page.locator("#extraInstructions"), page.locator("#restoreInstructions")
        expect(field).to_be_visible()
        expect(restore).to_be_hidden()
        page.evaluate("localStorage.setItem('sozai.lastInstructions.v1.' + document.getElementById('channelSelect').value, '水彩タッチでやわらかく')")
        page.reload()
        expect(restore).to_be_visible()
        restore.click()
        expect(field).to_have_value("水彩タッチでやわらかく")
        expect(restore).to_be_hidden()
        assert not errors, errors
        # 章の最後では範囲を守り、全場面が終わったらZIPにフォーカスするだけ。勝手に保存しない。
        last, _ = seed_chapters(root, f"finish{width}")
        page.goto(f"{origin}/materials/jobs/finish{width}")
        expect(page.locator("#rows .scene")).to_have_count(6)
        page.locator("#library-search summary").click()
        page.locator("#chapter-filter").select_option("i:1")
        advance = page.locator("#review-adopt-next")
        start.click()
        for no in (2, 3):
            expect(page.locator("#review-sentence")).to_have_text(f"場面{no}の原稿です。")
            advance.dblclick(delay=135)
        expect(dialog).to_be_hidden()
        expect(page.locator("#clear-view.next-reset")).to_be_focused()
        expect(page.locator("#rows .scene")).to_have_count(3)
        expect(page.locator("#download")).to_have_text("途中版ZIP")
        page.locator("#clear-view").click()
        expect(start).to_be_focused()
        start.click()
        for no in (4, 5, 6):
            expect(page.locator("#review-sentence")).to_have_text(f"場面{no}の原稿です。")
            if no == 6:
                advance.dblclick(delay=135)
            else:
                advance.click()
        expect(dialog).to_be_hidden()
        expect(page.locator("#download.dark")).to_be_focused()
        expect(page.locator("#download")).to_have_text("ZIPを保存")
        expect(page.locator("#review-next.dark")).to_have_count(0)
        assert len(store.load_library(last)["selections"]) == 6
        prepare = page.locator("#prepare-edit")
        expect(prepare).to_be_hidden()
        with page.expect_download() as saved:
            page.keyboard.press("Enter")
        assert saved.value.failure() is None
        expect(prepare).to_be_visible()
        expect(prepare).to_be_focused()
        expect(prepare).to_have_attribute("href", "https://hub.apprendre.jp/prepare/?from=studio")
        expect(prepare).to_have_attribute("rel", "noopener noreferrer")
        expect(page.locator("#download.dark")).to_have_count(0)
        expect(page.locator("#next-action")).to_be_hidden()
        assert prepare.evaluate("a => a.getBoundingClientRect().right <= innerWidth")
        page.locator("#undo").click()
        expect(page.locator("#download")).to_have_text("途中版ZIP")
        expect(prepare).to_be_hidden()
        with page.expect_download() as draft:
            page.locator("#download").click()
            page.locator("#export-confirm").click()
        assert draft.value.failure() is None
        expect(page.locator("#refresh")).to_be_enabled()
        expect(prepare).to_be_hidden()
        assert not errors, errors
        print(f"Chrome {width}px: grid, keys, saved layout, chapter scope and final ZIP focus passed", flush=True)
    finally:
        context.close()


def exercise_review_filter(browser, origin, root, width, output):
    job = f"reviewfilter{width}"
    d, _ = seed_chapters(root, job)
    lib = store.load_library(d)
    lib["display"].update({str(no): "none" for no in [2, 3, 4, 6]})
    lib["scene_edit_notes"]["3"] = "別の動画を使用"
    lib["flags"]["4"] = "採用を確認"
    store.commit_library(d, lib, "fixture")
    context = browser.new_context(viewport={"width": width, "height": 900}, service_workers="block")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local_only(route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc == urlsplit(origin).netloc:
            if route.request.method == "GET" or parsed.path.endswith(("/sync", "/selection", "/edit-note")):
                return route.continue_()
            errors.append(parsed.path)
        route.abort()

    context.route("**/*", local_only)
    try:
        page.goto(f"{origin}/materials/jobs/{job}")
        scenes = page.locator("#rows .scene")
        status = page.get_by_role("combobox", name="状態（G列）")
        shortcut = page.locator("#check-none-candidates")
        target = "素材なし・候補あり"
        expect(scenes).to_have_count(6)
        expect(shortcut).to_contain_text(target + " 3場面")
        page.locator("#library-search summary").click()
        status.select_option(target)
        expect(scenes).to_have_count(3)
        assert scenes.evaluate_all("items => items.map(el => el.dataset.no)") == ["2", "4", "6"]
        page.locator("#chapter-filter").select_option("i:2")
        expect(scenes).to_have_count(2)
        page.locator("#search").fill("場面4")
        page.locator('[data-filter="flagged"]').click()
        expect(scenes).to_have_count(1)
        expect(scenes).to_have_attribute("data-no", "4")
        page.locator("#review-next").click()
        expect(page.locator("#review-sentence")).to_have_text("場面4の原稿です。")
        expect(page.locator("#review-position")).to_have_text("1 / 1 場面")
        page.keyboard.press("Escape")
        # G列・章・検索・要修正を残したまま別の番号を確認し、元の一覧へ戻る。
        number = page.locator("#scene-jump-input")
        number.fill("No.001-9")
        number.press("Enter")
        expect(page.locator("#preview-dialog")).to_be_hidden()
        assert not number.evaluate("el => el.checkValidity()")
        number.fill("Ｎｏ．００１")
        number.press("Enter")
        expect(page.locator("#review-sentence")).to_have_text("場面1の原稿です。")
        page.keyboard.press("Escape")
        page.locator("#before-jump").click()
        expect(scenes).to_have_count(1)
        expect(scenes).to_have_attribute("data-no", "4")
        expect(status).to_have_value(target)
        expect(page.locator("#chapter-filter")).to_have_value("i:2")
        expect(page.locator("#search")).to_have_value("場面4")
        expect(page.locator('[data-filter="flagged"]')).to_have_attribute("aria-pressed", "true")
        page.reload()
        expect(status).to_have_value(target)
        expect(scenes).to_have_count(1)
        shortcut.click()
        expect(scenes).to_have_count(3)
        expect(page.locator("#chapter-filter")).to_have_value("")
        expect(page.locator("#search")).to_have_value("")
        assert store.load_library(d)["selections"] == lib["selections"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.screenshot(path=output / f"status-{width}.png")
        page.locator('[data-layout="grid"]').click()
        expect(page.locator(".grid-scene")).to_have_count(3)
        expect(page.locator(".grid-image img")).to_have_count(3)
        expect(page.locator(".grid-count").first).to_have_text("未採用の候補")
        page.locator("#review-next").click()
        expect(page.locator("#review-position")).to_have_text("1 / 3 場面")
        page.keyboard.press("ArrowRight")
        expect(page.locator("#review-sentence")).to_have_text("場面4の原稿です。")
        page.locator("#review-adopt-next").click()
        expect(page.locator("#review-sentence")).to_have_text("場面6の原稿です。")
        page.keyboard.press("Escape")
        expect(scenes).to_have_count(2)
        assert store.load_library(d)["display"]["4"] == "image"
        page.locator('[data-layout="list"]').click()
        field = page.locator("#scene-note-2")
        with page.expect_response(lambda r: r.url.endswith("/edit-note") and r.ok):
            field.fill("動画を使用")
        expect(field).to_be_focused()
        field.press("Tab")
        expect(scenes).to_have_count(1)
        expect(scenes).to_have_attribute("data-no", "6")
        scenes.locator('[data-action="select"]').first.click()
        expect(scenes).to_have_count(0)
        expect(status).to_have_value(target)
        expect(status.locator("option:checked")).to_have_text(target + "（0）")
        expect(shortcut).to_be_hidden()
        page.locator("#undo").click()
        expect(scenes).to_have_count(1)
        status.select_option("素材なし・編集指示あり")
        expect(scenes).to_have_count(2)
        page.locator("#clear-view").click()
        expect(status).to_have_value("")
        expect(scenes).to_have_count(6)
        assert not errors, errors
        print(f"Chrome {width}px: review status, scope, navigation, scene note, adoption and undo passed", flush=True)
    finally:
        context.close()
