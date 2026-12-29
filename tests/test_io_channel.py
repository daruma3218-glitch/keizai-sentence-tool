"""Offline heartbeat, authenticated one-time replies, input changes, time limits and revocation."""
import errno
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import io_contract as wire
import io_rescue as retry

KEY = "temporary-test-relay"
SCOPE = "timeline" if retry.TOOL == "narration" else "archive"


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.mode = ""
        self.sent = self.removed = 0
        self.good = True
        self.seq = 0
        self.after = {}
        for p in (patch.object(retry, "_channel", return_value=(KEY, self.exchange)),
                  patch.object(retry, "_after", self.after), patch.object(retry.time, "sleep"),
                  patch.object(retry, "_stats", dict(requests=0,accepted=0,recovered=0,held=0)),
                  patch.dict(retry.os.environ, {"STUDIO_IO_DISABLED":"0"})):
            p.start()
            self.addCleanup(p.stop)

    def inputs(self):
        return retry.facts(ready=True, equal=self.good, private=True, allowed=True, used=False,
                           published=False, ambiguous=False, separate=True, room=True, temporary=True)

    def exchange(self, method, path, body=None, timeout=3):
        if path == "hb/worker.json":
            now = time.time() - (61 if self.mode == "offline" else 0)
            engines = {retry.TOOL: "stale" if self.mode == "old" else retry.ENGINE}
            stamp = wire.seal(KEY, "ready", dict(ts=now, engines=engines, version=wire.VERSION,
                                                 scopes=[] if self.mode == "stop" else [SCOPE]))
            return 200, wire.raw(dict(ts=now, io_ready=stamp))
        if method == "POST":
            self.sent += 1
            self.req = wire.verify(KEY, "request", body)
            self.path = path
            if self.mode == "put_timeout":
                raise TimeoutError
            return 201, b""
        if method == "DELETE":
            self.removed += 1
            return 200, b""
        if self.mode == "timeout":
            self.seq += 1
            return 404, b""
        if self.mode == "network":
            raise OSError(errno.EIO, "lost")
        action = self.req["action"]
        terms = list(wire.BASE + wire.EXTRA[action])
        program = dict(terms=terms, digest=wire.program_digest(self.req, terms))
        payload = dict(request=dict(self.req), issued=int(time.time()), program=program)
        if self.mode == "transfer":
            payload["request"]["id"] = wire.PREFIX + "4"*32
        if self.mode == "delayed":
            payload["issued"] -= 33
        if self.mode == "wrong_binding":
            payload["request"]["snapshot"] = "a"*64
        if self.mode == "mismatch":
            program["digest"] = "f"*64
        if self.mode == "weaken":
            terms.pop()
        if self.mode == "hold":
            payload["program"] = None
        if self.mode == "changed":
            self.good = False
        if self.mode == "oversize":
            return 200, b" "*2049
        return 200, wire.raw(wire.seal("wrong" if self.mode == "invalid" else KEY, "answer", payload))

    def attempt(self):
        return retry.allow(SCOPE, "repeat", self.inputs, operation="private-job", snapshot=["private-media"])

    def test_approved_once_only_and_no_raw_input(self):
        permit = self.attempt()
        self.assertTrue(permit and permit())
        self.assertFalse(permit())
        self.assertEqual((self.sent,self.removed), (1,1))
        self.assertTrue(wire.valid(self.req))
        self.assertEqual(self.path, "req/" + self.req["id"] + ".json")
        self.assertNotIn("private", json.dumps(self.req))
        self.assertEqual(retry.status()["recovered"], 0)

    def test_unknown_input_stops_before_channel_and_refuses_overlap(self):
        self.good = None
        self.assertFalse(self.attempt())
        self.good = True
        with retry._gate:
            self.assertFalse(self.attempt())
        self.assertEqual(self.sent, 0)

    def test_absent_changed_or_disabled(self):
        for mode in ("offline","old","stop"):
            self.mode = mode
            self.after.clear()
            self.assertFalse(self.attempt())
        self.assertEqual(self.sent, 0)
        self.mode = ""
        self.after.clear()
        permit = self.attempt()
        self.mode = "stop"
        self.assertFalse(permit())
        self.mode = ""
        self.assertFalse(permit())
        with patch.dict(retry.os.environ, {"STUDIO_IO_DISABLED": "1"}):
            self.assertFalse(self.attempt())

    def test_malformed_late_withdrawn_or_replayed_never_activated(self):
        for mode in ("put_timeout", "network", "hold", "invalid", "mismatch", "transfer", "weaken", "changed",
                     "delayed", "wrong_binding", "oversize", "timeout"):
            with self.subTest(mode=mode):
                self.mode, self.good = mode, True
                self.after.clear()
                n = self.sent
                self.assertFalse(self.attempt())
                self.assertEqual(self.sent, n+1)
                self.assertEqual(self.removed, self.sent)
                self.assertFalse(self.attempt())
                self.assertEqual(self.sent, n+1)
        self.assertLessEqual(self.seq,65)
        self.assertEqual(retry.status()["accepted"],0)

    def test_deadline_while_waiting_revokes(self):
        with patch.object(retry.time, "monotonic", side_effect=[10, 10 + wire.BUDGET[retry.TOOL]]):
            self.assertFalse(self.attempt())
        self.assertEqual((self.sent,self.removed), (1,1))
