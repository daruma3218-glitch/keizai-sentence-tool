import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from migration_entry import MigrationGate, create_app


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.calls = []
        self.statuses = []

    def tearDown(self):
        self.tmp.cleanup()

    def app(self, environ, start):
        self.calls.append((environ["REQUEST_METHOD"], environ["PATH_INFO"]))
        start("200 OK", [])
        return [b"application"]

    def request(self, gate, method, path):
        return b"".join(gate({"REQUEST_METHOD": method, "PATH_INFO": path}, lambda status, headers: self.statuses.append(status)))

    def test_all_mutations_are_blocked_before_application(self):
        gate = MigrationGate(self.app, self.root)
        for method, path in [("POST", "/start"), ("POST", "/api/regenerate/example/1"), ("POST", "/api/scene-fix"), ("POST", "/api/resume/example"), ("DELETE", "/api/jobs/example"), ("PATCH", "/future-write-route")]:
            body = self.request(gate, method, path)
            self.assertIn(b"migration_readonly", body)
            self.assertEqual(self.statuses[-1], "503 Service Unavailable")
        self.assertEqual(self.calls, [])

    def test_read_and_login_requests_keep_normal_authentication(self):
        gate = MigrationGate(self.app, self.root)
        for method, path in [("GET", "/"), ("GET", "/download/example"), ("HEAD", "/version"), ("POST", "/login")]:
            self.assertEqual(self.request(gate, method, path), b"application")
        self.assertEqual(len(self.calls), 4)
        self.assertIn(b"migration_readonly", self.request(gate, "DELETE", "/login"))

    def test_marker_stops_an_active_service_without_restart(self):
        gate = MigrationGate(self.app, self.root, "active")
        self.assertEqual(self.request(gate, "POST", "/start"), b"application")
        marker = self.root / ".migration-readonly"
        marker.touch()
        self.assertIn(b"migration_readonly", self.request(gate, "POST", "/start"))
        marker.unlink()
        self.assertEqual(self.request(gate, "POST", "/start"), b"application")

    def test_invalid_or_missing_storage_fails_closed(self):
        gate = MigrationGate(self.app, self.root / "absent", "active")
        self.assertIn(b"migration_readonly", self.request(gate, "POST", "/start"))
        with self.assertRaises(ValueError):
            MigrationGate(self.app, self.root, "typo")
        with patch.object(Path, "stat", side_effect=PermissionError):
            self.assertTrue(MigrationGate(self.app, self.root, "active").read_only())

    def test_preloaded_parent_starts_no_watchers_and_worker_shares_them(self):
        import os
        from types import SimpleNamespace
        from migration_entry import WorkerRuntime
        starts = []
        fake = SimpleNamespace(studio_operations=SimpleNamespace(
            compact_on_start=lambda module, readonly: starts.append(("compaction", os.getpid()))))
        def install(module, root):
            starts.append(("guard", os.getpid()))
            return self.app
        def start(module, readonly):
            self.assertFalse(readonly())
            starts.append(("vault", os.getpid()))
        with patch.dict(os.environ, {"RENDER_SERVICE_ID": "test"}), \
                patch("memory_watch.start") as memory_start, \
                patch("migration_entry.threading.Thread") as heartbeat, \
                patch("deploy_guard.install", install), patch("material_vault.start", start), \
                patch("restart_followup.start", lambda module, readonly: starts.append(("followup", os.getpid()))), \
                patch("job_recovery.WorkerRecovery", lambda module: lambda: None):
            serving = WorkerRuntime(fake, self.root, "active")
            self.assertEqual(starts, [])
            memory_start.assert_not_called()
            heartbeat.assert_not_called()
            with patch("os.getpid", return_value=1234):
                self.request(serving, "GET", "/version")
                self.request(serving, "POST", "/api/material-jobs/one/export")
                self.assertEqual(starts, [("guard", 1234), ("compaction", 1234), ("vault", 1234), ("followup", 1234)])
                heartbeat.return_value.start.assert_called_once()
                memory_start.assert_called_once()
            with patch("os.getpid", return_value=4321):
                self.request(serving, "GET", "/version")
                self.assertEqual(starts[-4:], [("guard", 4321), ("compaction", 4321), ("vault", 4321), ("followup", 4321)])
                self.assertEqual(heartbeat.return_value.start.call_count, 2)
                self.assertEqual(memory_start.call_count, 2)

    def test_memory_setting_comes_before_the_studio_is_loaded(self):
        order = []
        with patch.dict("os.environ", {"APP_PASSWORD": "x", "SECRET_KEY": "x", "DATA_DIR": str(self.root), "MIGRATION_ACCESS": "active"}, clear=True), \
                patch("image_memory.keep_memory_returnable", lambda: order.append("memory") or True), \
                patch("migration_entry.importlib.import_module", lambda name: order.append(name)):
            create_app()
        self.assertEqual(order, ["memory", "app"])

    def test_empty_credentials_cannot_turn_off_auth(self):
        with patch.dict("os.environ", {"APP_PASSWORD": "", "SECRET_KEY": "", "DATA_DIR": str(self.root)}, clear=True):
            with self.assertRaises(RuntimeError):
                create_app()


if __name__ == "__main__":
    unittest.main()
