"""Data-only recovery contract. Identical on the worker and both application servers."""
from __future__ import annotations

import errno
import hashlib
import hmac
import itertools
import json
import re
import time

KIND = "io_rescue_v1"
PREFIX = "io-v1-"
VERSION = "20261229.1"
BUDGET = {"narration": 110, "sozai": 42}
# The worker never receives source contents, identities, paths or exception messages.
SCOPES = {
    "timeline": ("narration", ("spare", "repeat")),
    "archive": ("sozai", ("spare", "repeat")),
    "workbook": ("sozai", ("spare", "repeat")),
    "capacity": ("sozai", ("scan",)),
}
SPACE = frozenset((errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)))
INTERRUPTED = frozenset(getattr(errno, n) for n in ("EAGAIN", "EINTR", "EBUSY", "ESTALE", "ETIMEDOUT")
                        if hasattr(errno, n))
# These names are the entire AI vocabulary. A candidate cannot select a destination,
# open a file, change data, skip a safety check, change a limit or perform an action.
FIELDS = ("ready", "equal", "private", "allowed", "used", "published", "ambiguous",
          "separate", "room", "temporary", "complete")
BASE = ("ready", "equal", "private", "allowed", "!used", "!published", "!ambiguous")
EXTRA = {"spare": ("separate", "room"), "repeat": ("temporary",), "scan": ("complete",)}


def action(exc):
    if isinstance(exc, OSError):
        if exc.errno in SPACE:
            return "spare"
        if exc.errno in INTERRUPTED:
            return "repeat"
    return None


def decision(kind, inputs):
    if (kind not in EXTRA or type(inputs) is not dict or set(inputs) != set(FIELDS)
            or any(type(value) is not bool for value in inputs.values())):
        return False
    if not (inputs["ready"] and inputs["equal"] and inputs["private"] and inputs["allowed"]):
        return False
    if inputs["used"] or inputs["published"] or inputs["ambiguous"]:
        return False
    if kind == "spare":
        return inputs["room"] and inputs["separate"]
    if kind == "repeat":
        return inputs["temporary"]
    return inputs["complete"]


def valid_terms(kind, terms):
    return (kind in EXTRA and type(terms) is list and len(terms) == len(BASE + EXTRA[kind])
            and all(type(t) is str for t in terms) and sorted(terms) == sorted(BASE + EXTRA[kind]))


def evaluate(kind, terms, inputs):
    return (decision(kind, inputs) and valid_terms(kind, terms)
            and all(inputs[t.removeprefix("!")] == (not t.startswith("!")) for t in terms))


def exercise(kind, terms):
    """Run positive and negative assignments independently of the caller's native checks."""
    if not valid_terms(kind, terms):
        raise ValueError("unknown recovery rule")
    for bits in itertools.product((True, False), repeat=len(FIELDS)):
        inputs = dict(zip(FIELDS, bits))
        result = all(inputs[t.removeprefix("!")] != t.startswith("!") for t in terms)
        if result != decision(kind, inputs):
            raise ValueError("rule mismatch")
    return terms


def raw(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(raw(value)).hexdigest()


def fault(request):
    return digest([VERSION, request["engine"], request["tool"], request["scope"], request["action"]])


def formula(terms):
    return " and ".join(("not " if t.startswith("!") else "") +
                        chr(ord("A") + FIELDS.index(t.lstrip("!"))) for t in terms)


def program_digest(request, terms):
    return digest([fault(request), formula(terms)])


def seal(key, label, data):
    if not isinstance(key, str) or not key:
        raise ValueError("missing relay")
    mac = hmac.digest(key.encode(), b"studio-io-v1\0" + label.encode("ascii") + b"\0" + raw(data), "sha256")
    return dict(data, proof=mac.hex())


def verify(key, label, envelope):
    if type(envelope) is not dict:
        raise ValueError("envelope")
    data = dict(envelope)
    sig = data.pop("proof", None)
    if (type(sig) is not str or not re.fullmatch("[0-9a-f]{64}", sig)
            or not hmac.compare_digest(sig, seal(key, label, data)["proof"])):
        raise ValueError("signature")
    return data


def valid(request):
    return (type(request) is dict
            and set(request) == {"kind", "id", "tool", "scope", "action", "engine", "version", "created",
                                 "operation", "snapshot"}
            and request["kind"] == KIND and request["version"] == VERSION
            and type(request["scope"]) is str and request["scope"] in SCOPES
            and request["tool"] == SCOPES[request["scope"]][0]
            and request["action"] in SCOPES[request["scope"]][1]
            and type(request["created"]) is int and -3 <= time.time() - request["created"] < BUDGET[request["tool"]]
            and type(request["id"]) is str and bool(re.fullmatch(PREFIX + "[0-9a-f]{32}", request["id"]))
            and all(type(request[k]) is str and re.fullmatch("[0-9a-f]{64}", request[k])
                    for k in ("engine", "operation", "snapshot")))
