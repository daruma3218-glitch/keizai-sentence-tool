"""手元だけの模擬サーバー。実際のスクリプトをChromeに登録し、入口以外を再送しないことも調べる。"""
from __future__ import annotations

import logging
from pathlib import Path
import threading
from time import monotonic

from flask import Flask, render_template, request
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]


def run():
    app = Flask("entry-demo", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.add_url_rule("/studio-entry-recovery.js", endpoint="static", defaults={"filename": "studio-entry-recovery.js"})
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    calls, results, plan = [], [], []

    @app.route("/", methods=["GET", "POST"])
    @app.route("/materials")
    @app.route("/api/test")
    @app.route("/login")
    def page():
        status = plan.pop(0) if plan else 200
        calls.append((request.method, request.path, status))
        headers = {"Cache-Control": "no-store"}
        if status == 302:
            headers["Location"] = "/login"
        if status == 599:
            status = 502
            headers["Retry-After"] = "60"
        return "<html><head>" + render_template("_studio_icons.html") + "</head><body>result</body></html>", status, headers

    server = make_server("127.0.0.1", 0, app, threaded=True)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    base = "http://127.0.0.1:" + str(server.server_port)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            for width in (1366, 390):
                ctx = browser.new_context(viewport={"width": width, "height": 850})
                tab = ctx.new_page()
                tab.set_default_timeout(47000)
                errors = []
                tab.on("pageerror", lambda e: errors.append(str(e)))

                def visit(path, statuses, expected, count):
                    calls.clear()
                    plan[:] = statuses
                    start = monotonic()
                    response = tab.goto(base + path)
                    assert response.status == expected and len(calls) == count, (path, calls, response.status)
                    assert not plan, (path, plan)
                    results.append((width, path, statuses, response.status, len(calls), round(monotonic() - start, 1)))

                # 初回訪問には効かない。通常の成功画面で登録してから試す。
                visit("/materials", [200], 200, 1)
                tab.wait_for_function("navigator.serviceWorker.ready.then(reg => !!reg.active)")
                visit("/", [502, 200], 200, 2)
                assert tab.evaluate("Boolean(navigator.serviceWorker.controller)")
                visit("/materials", [504, 200], 200, 2)
                visit("/", [302, 200], 200, 2)
                assert tab.url == base + "/login"
                for path, status in [("/", 401), ("/", 403), ("/", 503), ("/?channel_id=test", 502),
                                     ("/login", 502), ("/api/test", 502), ("/materials", 599)]:
                    visit(path, [status], 502 if status == 599 else status, 1)
                for verb in ("GET", "POST"):
                    calls.clear()
                    plan[:] = [502]
                    assert tab.evaluate("verb => fetch('/', {method:verb}).then(r=>r.status)", verb) == 502
                    assert calls == [(verb, "/", 502)]
                calls.clear()
                plan[:] = [502]
                with tab.expect_navigation() as nav:
                    tab.evaluate("() => { const f=document.createElement('form'); f.action='/'; f.method='POST';"
                                 " document.body.append(f); f.submit(); }")
                assert nav.value.status == 502 and calls == [("POST", "/", 502)]
                if width == 1366:
                    visit("/", [502] * 4, 502, 4)
                assert not errors, errors
                assert tab.evaluate("caches.keys()") == []
                ctx.close()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
    print("ENTRY_OK", results)


if __name__ == "__main__":
    run()
