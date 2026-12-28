"""Signed display options delivered via the existing worker heartbeat. No executable content."""
import base64
import hashlib
import json
import os
from pathlib import Path
import threading
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


ROOT = Path(__file__).resolve().parent
FILES = ("material_views.py", "material_view_catalog.json", "static/material_view.js",
         "static/material_library.js", "templates/material_library.html", "material_routes.py", "static/material_comments.js")
PURPOSE = "sozai-view-options-v1"
PUBLIC_KEY = "66ce72f3330f22d25493b8f5c5cccf85407488830ceb65ffc8232894282efe4a"
TTL = 3600
_LOCK = threading.Lock()
_latest = (0, (), "")


def engine():
    h = hashlib.sha256()
    for name in FILES:
        h.update(name.encode() + b"\0" + (ROOT / name).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


try:
    CATALOG = json.loads((ROOT / "material_view_catalog.json").read_bytes())
    ENGINE = engine()
except (OSError, ValueError):
    CATALOG, ENGINE = {}, ""


def disabled():
    return not ENGINE or os.environ.get("MATERIAL_VIEWS_DISABLED", "").lower() in ("1", "true", "yes", "on")


def offer(packet):
    """Only a newer, signed, complete set for this exact UI build may replace the current options."""
    global _latest
    if disabled() or not isinstance(packet, dict) or set(packet) != {"issued", "topics", "signature", "engine", "purpose"}:
        return False
    issued, topics = packet["issued"], packet["topics"]
    if (type(issued) is not int or not 0 <= time.time() - issued < TTL or issued <= _latest[0]
            or packet["purpose"] != PURPOSE or packet["engine"] != ENGINE
            or not isinstance(topics, list) or len(topics) > len(CATALOG)
            or any(not isinstance(k, str) or k not in CATALOG for k in topics)
            or topics != sorted(set(topics)) or not isinstance(packet["signature"], str)
            or len(packet["signature"]) != 88):
        return False
    body = {k: v for k, v in packet.items() if k != "signature"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    try:
        sig = base64.b64decode(packet["signature"], validate=True)
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY)).verify(sig, raw)
    except Exception:
        return False
    with _LOCK:
        if issued <= _latest[0]:
            return False
        _latest = (issued, tuple(topics), hashlib.sha256(raw).hexdigest())
    return True


def snapshot():
    issued, topics, digest = _latest
    return (0, (), "") if disabled() or not 0 <= time.time() - issued < TTL else (issued, topics, digest)


def status():
    issued, _, digest = snapshot()
    return {"engine": "" if disabled() else ENGINE, "issued": issued, "digest": digest}


def options():
    issued, topics, _ = snapshot()
    return {"issued": issued, "until": issued + TTL if issued else 0,
            "choices": [{"id": k, "label": CATALOG[k][0], "terms": CATALOG[k][1]} for k in topics]}
