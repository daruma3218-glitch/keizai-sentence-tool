"""Emergency handoff after an isolated, uncommitted I/O failure. No successful-path requests."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid

import io_contract as wire

ROOT = Path(__file__).resolve().parent
TOOL = "narration" if (ROOT / "services/timeline.py").is_file() else "sozai"
FILES = (
    ("services/timeline.py", "services/audio_combiner.py", "services/timeline_refresh.py", "main.py", "deploy_guard.py")
    if TOOL == "narration" else
    ("material_routes.py", "material_restage.py", "material_review.py", "operation_storage.py", "studio_operations.py",
     "material_vault.py", "material_store.py", "channel_access.py", "app.py", "deploy_guard.py")
) + ("io_rescue.py", "io_contract.py")


def _engine():
    h = hashlib.sha256()
    for filename in FILES:
        h.update(filename.encode() + b"\0" + (ROOT / filename).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


try:
    ENGINE = _engine()
except OSError:
    ENGINE = ""
_gate = threading.Lock()
_stats_lock = threading.Lock()
_stats = dict(requests=0, accepted=0, recovered=0, held=0)
_after = {}


def disabled():
    return not ENGINE or os.getenv("STUDIO_IO_DISABLED", "").lower() in ("1", "true", "yes", "on")


def status():
    try:
        _channel()
        configured = True
    except Exception:
        configured = False
    with _stats_lock:
        return dict(version=wire.VERSION, engine="" if disabled() else ENGINE, configured=configured, **_stats)


def count(name):
    with _stats_lock:
        _stats[name] += 1


def facts(*, ready, equal, private, allowed, used, published, ambiguous, separate=False,
          room=False, temporary=False, complete=False):
    return dict(ready=ready, equal=equal, private=private, allowed=allowed, used=used, published=published,
                ambiguous=ambiguous, separate=separate, room=room, temporary=temporary, complete=complete)


def _channel():
    if TOOL == "narration":
        from services import subscription_runtime as relay
    else:
        import subscription_runtime as relay
    conf = relay.relay_r2_conf()
    if not conf:
        raise ValueError("no relay")
    base = "/storage/v1/object/" + relay.BUCKET + "/"

    def exchange(method, name, data=None, timeout=3):
        return relay.relay_storage(conf, method, base + name, data, timeout=timeout)
    return conf["secret"], exchange


def ready(key, exchange, scope):
    status_code, body = exchange("GET", "hb/worker.json")
    if status_code != 200 or len(body) > 32768:
        return False
    packet = json.loads(body)
    stamp = wire.verify(key, "ready", packet.get("io_ready"))
    return (type(stamp.get("scopes")) is list and scope in stamp["scopes"]
            and stamp["version"] == wire.VERSION and stamp["ts"] == packet.get("ts")
            and -3 <= time.time() - stamp["ts"] <= 60 and stamp["engines"].get(TOOL) == ENGINE)


def confirm(req, response, key, check):
    answer = wire.verify(key, "answer", response)
    if (set(answer) != {"request", "issued", "program"} or answer["request"] != req
            or not wire.valid(req) or req["engine"] != ENGINE or req["tool"] != TOOL
            or type(answer["issued"]) is not int or answer["issued"] < req["created"] - 3
            or not -3 <= time.time() - answer["issued"] < 20):
        return False
    patch = answer["program"]
    if type(patch) is not dict or set(patch) != {"terms", "digest"}:
        return False
    terms = wire.exercise(req["action"], patch["terms"])
    return (patch["digest"] == wire.program_digest(req, terms) and not disabled()
            and wire.evaluate(req["action"], terms, check()))


def _bound(key, scope, operation, snapshot):
    # Only one-way, keyed bindings leave this process. No job ID or source content.
    op = wire.seal(key, "operation", dict(tool=TOOL, scope=scope, operation=operation))["proof"]
    value = wire.seal(key, "snapshot", dict(operation=op, input=snapshot))["proof"]
    return dict(operation=op, snapshot=value)


def _permit(key, exchange, req, limit):
    lock = threading.Lock()
    consumed = False

    def final():
        # Only the original, live caller gets this closure, never a later job or restart.
        nonlocal consumed
        with lock:
            if consumed:
                return False
            consumed = True
        try:
            return (not disabled() and wire.valid(req) and time.monotonic() < limit
                    and ready(key, exchange, req["scope"]) and time.monotonic() < limit
                    and wire.valid(req) and not disabled())
        except Exception:
            return False

    return final


def _ask(scope, action, check, limit, operation, snapshot):
    key, exchange = _channel()
    if not ready(key, exchange, scope):
        return False
    req = dict(kind=wire.KIND, version=wire.VERSION, tool=TOOL, scope=scope, action=action,
               engine=ENGINE, id=wire.PREFIX + uuid.uuid4().hex, created=int(time.time()),
               **_bound(key, scope, operation, snapshot))
    name = req["id"] + ".json"
    if not wire.valid(req) or disabled() or not wire.decision(action, check()):
        return False
    received = False
    try:
        code, _ = exchange("POST", "req/" + name, wire.seal(key, "request", req))
        if code not in (200, 201):
            return False
        count("requests")
        for _ in range(65):
            if disabled() or not wire.valid(req) or time.monotonic() >= limit - 3:
                return False
            time.sleep(1.5)
            code, data = exchange("GET", "res/" + name)
            if code == 404:
                continue
            if code != 200 or len(data) > 2048:
                return False
            received = True
            if not (time.monotonic() < limit and confirm(req, json.loads(data), key, check)):
                return False
            return _permit(key, exchange, req, limit)
        return False
    finally:
        # A timed-out PUT can still be present. The UUID belongs exclusively to this call.
        try:
            exchange("DELETE", ("res/" if received else "req/") + name, timeout=2)
        except Exception:
            pass


def allow(scope, action, check, *, operation, snapshot):
    """One live decision per invocation. Recheck the actual inputs on both sides of the wait."""
    if (disabled() or not operation or not snapshot or scope not in wire.SCOPES or wire.SCOPES[scope][0] != TOOL
            or action not in wire.SCOPES[scope][1] or not _gate.acquire(blocking=False)):
        return False
    try:
        now = time.monotonic()
        if now < _after.get((scope, action), 0) or not wire.decision(action, check()):
            return False
        _after[scope, action] = now + 300
        budget = wire.BUDGET[TOOL]
        permit = _ask(scope, action, check, now + budget, operation, snapshot)
        if (callable(permit) and not disabled()
                and time.monotonic() < now + budget and wire.decision(action, check())):
            count("accepted")
            _after[scope, action] = 0
            return permit
        count("held")
    except Exception:
        count("held")
    finally:
        _gate.release()
    return False
