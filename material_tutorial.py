"""Read-only lessons. No project or account data is used by these routes."""
from pathlib import Path

from flask import request, send_file

URL = "https://keizai-sentence-tool-kouta.onrender.com/howto"
ROOT = Path(__file__).resolve().parent / "tutorial"
# Fixed public resources only. Never resolve a filename supplied by the visitor.
FILES = {
    "/howto": ("index.html", "text/html"),
    "/howto/": ("index.html", "text/html"),
    "/howto/guide.css": ("guide.css", "text/css"),
    "/howto/guide.js": ("guide.js", "text/javascript"),
    "/howto/video.mp4": ("video.mp4", "video/mp4"),
    "/howto/manual.pdf": ("manual.pdf", "application/pdf"),
    "/howto/practice": ("practice.html", "text/html"),
}


def _lesson():
    name, mime = FILES[request.path]
    # Range requests allow seeking without downloading the entire video or PDF.
    response = send_file(ROOT / name, mimetype=mime, conditional=True, max_age=0)
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if mime == "text/html":
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # The downloadable practice page already restricts content to inline data.
        policy = "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        if name == "index.html":
            policy += "; default-src 'none'; style-src 'self'; script-src 'self'; media-src 'self'"
        response.headers["Content-Security-Policy"] = policy
    return response


def register(app):
    app.jinja_env.globals["tutorial_url"] = URL
    for path in FILES:
        app.add_url_rule(path, "material_tutorial", _lesson, methods=["GET"],
                         provide_automatic_options=False)
