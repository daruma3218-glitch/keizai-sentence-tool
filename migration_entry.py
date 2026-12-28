"""Gunicorn entry point that keeps a restored service read-only until cutover.

Use `gunicorn 'migration_entry:create_app()'` with this directory and the pinned source
checkout on PYTHONPATH. Existing source files and stored jobs are unchanged.
"""
import importlib
import json
import os
import threading
import time
from pathlib import Path


class MigrationGate:
    def __init__(self, application, data_dir, mode="readonly", prepare=None):
        if mode not in {"readonly", "active"}:
            raise ValueError("MIGRATION_ACCESS must be readonly or active")
        self.application = application
        self.data_dir = Path(data_dir)
        self.mode = mode
        self.prepare = prepare

    def read_only(self):
        if self.mode == "readonly":
            return True
        try:
            # stat (rather than exists) distinguishes an unavailable disk from
            # an intentionally absent marker. Disk errors fail closed.
            if not self.data_dir.is_dir():
                return True
            (self.data_dir / ".migration-readonly").stat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def __call__(self, environ, start_response):
        method = environ.get("REQUEST_METHOD", "GET").upper()
        path = environ.get("PATH_INFO", "")
        login = method == "POST" and path == "/login"
        readonly = self.read_only()
        if method not in {"GET", "HEAD", "OPTIONS"} and not login and readonly:
            body = json.dumps({"ok": False, "code": "migration_readonly", "error": "移行確認中のため、新規生成・再生成・変更は一時停止しています。保存済みの結果は閲覧・ダウンロードできます。"}, ensure_ascii=False).encode("utf-8")
            start_response("503 Service Unavailable", [("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("Retry-After", "300")])
            return [body]
        if not readonly and self.prepare:
            self.prepare()
        return self.application(environ, start_response)


def _poll_heartbeat():
    """Keep archive proofs arriving even though health probes no longer poll the relay."""
    import memory_watch
    from subsk_gateway import _worker_alive
    while True:
        with memory_watch.phase("heartbeat", detail=False):
            _worker_alive()
        time.sleep(10)


class WorkerRuntime:
    """Gunicorn can load the factory in its parent before forking.

    A thread started in the parent never sees a worker's in-memory requests,
    export events or write locks. Start all of them once, at the first WSGI
    request in the serving process.
    """
    def __init__(self, module, root, mode):
        self.module, self.root, self.mode = module, root, mode
        self.lock = threading.Lock()
        self.application = self.pid = None

    def __call__(self, environ, start_response):
        with self.lock:
            if self.pid != os.getpid():
                from deploy_guard import install
                from job_recovery import WorkerRecovery
                import material_vault
                import memory_watch
                import release_cleanup
                import restart_followup
                module = self.module
                gate = MigrationGate(install(module, self.root), self.root, self.mode,
                                     prepare=WorkerRecovery(module))
                if os.environ.get("RENDER_SERVICE_ID"):
                    memory_watch.start()
                module.studio_operations.compact_on_start(module, gate.read_only)
                material_vault.start(module, gate.read_only)
                if self.mode == "active" and os.environ.get("RENDER_SERVICE_ID"):
                    threading.Thread(target=_poll_heartbeat, name="studio-heartbeat", daemon=True).start()
                    restart_followup.start(module, gate.read_only)
                # いちばん外側に置く。自分の依頼を「書き込み中」と数えて、片付けを見送らないため
                self.application = release_cleanup.ReleaseCleanup(gate, module, gate.read_only)
                self.pid = os.getpid()
                print(f"[production-history] worker={self.pid} initialized", flush=True)
            app = self.application
        return app(environ, start_response)


def create_app():
    for key in ("APP_PASSWORD", "SECRET_KEY", "DATA_DIR"):
        if not os.environ.get(key, "").strip():
            raise RuntimeError(f"Migration entry requires {key}")
    root = Path(os.environ["DATA_DIR"])
    if not root.is_dir():
        raise RuntimeError("Restored DATA_DIR must exist before application startup")
    mode = os.environ.get("MIGRATION_ACCESS", "readonly")
    if mode not in {"readonly", "active"}:
        raise RuntimeError("Invalid MIGRATION_ACCESS")
    from image_memory import keep_memory_returnable
    print(f"[memory] return finished memory at once: {keep_memory_returnable()}", flush=True)
    return WorkerRuntime(importlib.import_module("app"), root, mode)


# Gunicorn's factory syntax migration_entry:create_app() avoids import-time
# side effects when the gate is unit tested.
