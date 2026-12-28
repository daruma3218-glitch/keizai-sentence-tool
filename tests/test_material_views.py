"""The optional display set must fail closed without blocking a heartbeat or other features."""
import base64
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import material_views as views
import subsk_gateway as relay


@pytest.fixture
def sign(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(views, "_latest", (0, (), ""))
    monkeypatch.setattr(views, "PUBLIC_KEY", key.public_key().public_bytes_raw().hex())
    monkeypatch.delenv("MATERIAL_VIEWS_DISABLED", raising=False)

    def signed(age=5, **fields):
        doc = dict(issued=int(time.time()) - age, topics=["many_open"], purpose=views.PURPOSE, engine=views.ENGINE)
        doc.update(fields)
        raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        return dict(doc, signature=base64.b64encode(key.sign(raw)).decode())

    return signed


def test_complete_set_ack_revocation_and_expiry(sign, monkeypatch):
    assert views.ENGINE and views.engine() == views.ENGINE and len(views.CATALOG) == 12
    first = sign(40)
    assert views.offer(first)
    assert not views.offer(first)
    assert views.status()["digest"] and set(views.status()) == {"issued", "digest", "engine"}
    assert views.options()["choices"][0]["terms"] == {"pending": 2}
    assert views.offer(sign(30, topics=["hold_rows", "none_rows"]))
    assert [o["id"] for o in views.options()["choices"]] == ["hold_rows", "none_rows"]
    assert views.offer(sign(20, topics=[]))
    assert not views.offer(first) and views.options()["choices"] == []
    packet = sign()
    assert views.offer(packet)
    monkeypatch.setenv("MATERIAL_VIEWS_DISABLED", "on")
    assert not views.status()["engine"] and not views.options()["choices"]
    monkeypatch.delenv("MATERIAL_VIEWS_DISABLED")
    monkeypatch.setattr(views.time, "time", lambda: packet["issued"] + views.TTL)
    assert not views.options()["choices"] and not views.status()["digest"]


def test_refuse_wrong_content_and_ignore_bad_relay(sign, monkeypatch):
    original = sign(90)
    assert views.offer(original)
    expected = views.status()
    for packet in [sign(-300), sign(views.TTL), sign(engine="a"*64), sign(purpose="wrong"),
                   sign(topics=["unknown"]), sign(topics=["many_open"]*2), sign(tags="extra"),
                   sign(topics=[1]), sign(topics=["none_rows", "hold_rows"]), dict(sign(), topics=["hold_rows"]),
                   dict(sign(), signature="?"*88), sign(issued=True), sign(topics={}), [], "bad", None]:
        assert not views.offer(packet)
    assert views.status() == expected

    def heartbeat(packet, age=0):
        hb = json.dumps(dict(ts=time.time()-age, material_views=packet)).encode()
        monkeypatch.setattr(relay, "_storage", lambda *a, **kw: (200, hb))
        return relay._worker_alive()

    assert heartbeat({"bad": "content"})
    assert not heartbeat(sign(), 99999)
    assert views.status() == expected
    assert heartbeat(sign())
    assert views.status()["issued"] > expected["issued"]


def test_browser_rules_offline():
    result = subprocess.run(["node", str(views.ROOT / "tests/check_view_options.js")], check=True,
                            capture_output=True, timeout=25)
    assert b"options-ok 12 8640" in result.stdout
