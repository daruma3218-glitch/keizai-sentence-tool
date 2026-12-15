"""Authenticated, bookmarkable diagram workspace. The diagram service owns the originals."""
import re
from urllib.parse import urlencode

from flask import abort, make_response, render_template, request

ORIGIN = "https://zukai.apprendre.jp"
BASE = "/materials/diagram"
JOB = re.compile(r"[a-zA-Z0-9_-]{1,128}")


def workspace(diagram_id):
    # Only allow the three known views and identifiers. Never forward arbitrary
    # URLs, browser credentials, manuscripts or query strings to another app.
    params = {}
    path = BASE
    if diagram_id is not None:
        if not JOB.fullmatch(diagram_id):
            abort(404)
        path += "/jobs/" + diagram_id
        if request.args.get("photo") == "full":
            params["photo"] = "full"
    else:
        if request.path == BASE + "/history":
            path += "/history"
        elif "retry" in request.args:
            value = request.args.get("retry", "")
            if not JOB.fullmatch(value):
                abort(400)
            params["retry"] = value
        card = request.args.get("card", "")
        if card and "retry" not in params:
            if not re.fullmatch(r"[a-zA-Z0-9]{8}", card):
                abort(400)
            params["card"] = card
    suffix = "?" + urlencode(params) if params else ""
    response = make_response(render_template("material_diagram.html", frame_src=ORIGIN + path + suffix,
                                             card=params.get("card", ""), diagram_id=diagram_id))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'; frame-src " + ORIGIN
    response.headers["Referrer-Policy"] = "same-origin"
    return response
