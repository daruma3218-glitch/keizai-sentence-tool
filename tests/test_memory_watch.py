"""Offline diagnostics checks. No staff files, real uploads or remote operations."""
import io
from pathlib import Path
import sys

from flask import Flask
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as studio
import memory_watch as memory


def fake_files(monkeypatch, data):
    def read(path, mode):
        assert mode == "rb"
        if path not in data:
            raise FileNotFoundError
        return io.BytesIO(data[path])
    monkeypatch.setattr(memory, "open", read, raising=False)


def test_cgroup_v2_and_worker_are_distinct(monkeypatch):
    fake_files(monkeypatch, {
        "/proc/self/status": b"Name:\tworker\nVmHWM:\t204800 kB\nVmRSS:\t102400 kB\n",
        "/sys/fs/cgroup/memory.current": b"536870912\n",
        "/sys/fs/cgroup/memory.stat": b"anon 125829120\nfile 402653184\nshmem 1048576\ninactive_file 314572800\n",
    })
    assert memory.read_memory() == dict(rss=100, hwm=200, group=512, anon=120, file=384, shmem=1, inactive_file=300)


def test_legacy_group_and_missing_counters(monkeypatch):
    fake_files(monkeypatch, {
        "/sys/fs/cgroup/memory.current": b"unknown",
        "/sys/fs/cgroup/memory/memory.usage_in_bytes": b"268435456",
        "/sys/fs/cgroup/memory/memory.stat": b"total_cache 5242880\ntotal_rss 209715200\ntotal_shmem 5242880\n",
    })
    assert memory.read_memory() == dict(group=256, file=5, anon=200, shmem=5)
    fake_files(monkeypatch, {})
    assert memory.read_memory() == {}


def test_temp_storage_is_a_category_not_a_path(monkeypatch):
    monkeypatch.setattr(memory.tempfile, "gettempdir", lambda: "/tmp/private")
    monkeypatch.setattr(memory.os.path, "realpath", lambda p: p)
    mounts = ("1 0 0:1 / / rw - overlay overlay rw\n"
              "2 1 0:2 / /tmp rw - tmpfs tmpfs rw\n"
              "3 1 0:3 / /tmp/priv rw - ext4 private-device rw\n")
    monkeypatch.setattr(memory, "open", lambda *args, **kwargs: io.StringIO(mounts), raising=False)
    assert memory._temp_storage() == "tmpfs"
    mounts = "not available\n"
    assert memory._temp_storage() == "unknown"


@pytest.fixture
def observed(monkeypatch):
    counters = dict(rss=100, hwm=112, group=488, inactive_file=330)
    watch = memory.Watch(512)
    monkeypatch.setattr(memory, "_current", watch)
    monkeypatch.setattr(memory, "read_memory", lambda: counters.copy())
    watch._sample(500, initial=True)
    return watch, counters


def test_pressure_before_completion_and_nested_work(observed, capsys):
    watch, counters = observed
    start = memory.begin("generation")
    quiet = memory.begin("image", detail=False)
    out = capsys.readouterr().out
    assert "begin op=generation" in out and "pressure" not in out
    counters.update(rss=430, hwm=450, group=495, inactive_file=20)
    watch._sample(watch.last_log + 10)
    out = capsys.readouterr().out
    assert "pressure " in out and "active=generation:1,image:1" in out and "rss=430" in out
    watch._sample(watch.last_log + 0.1)
    assert not capsys.readouterr().out
    counters.update(rss=108, group=280, inactive_file=100)
    memory.end(quiet)
    memory.end(start)
    lines = capsys.readouterr().out.splitlines()
    assert any("end op=generation" in s and "peak_rss=430" in s and "peak_group=495" in s for s in lines)
    assert not watch.active


def test_short_peak_is_visible_after_rss_returns(observed, capsys):
    watch, counters = observed
    capsys.readouterr()
    counters.update(hwm=190)
    watch._sample(watch.last_log + 1)
    assert "hwm=190" in capsys.readouterr().out
    watch._sample(watch.last_log + 1)
    assert not capsys.readouterr().out


def test_http_records_only_known_labels_and_releases_errors(observed, capsys):
    watch, _ = observed
    app = Flask(__name__)
    app.testing = True
    memory.attach(app)

    @app.route("/export/<key>", endpoint="materials.export", methods=["POST"])
    def export(key):
        raise ValueError("private-value")

    @app.route("/version")
    def version():
        return "ok"

    c = app.test_client()
    with pytest.raises(ValueError, match="private-value"):
        c.post("/export/private-value?key=secret-value", data="raw-payload",
               headers={"X-User": "user-identifier"})
    assert not watch.active
    output = capsys.readouterr().out
    assert "begin op=materials.export" in output and "end op=materials.export" in output
    for forbidden in ("private-value", "secret-value", "raw-payload", "user-identifier", "/export/"):
        assert forbidden not in output
    assert c.get("/version").status_code == 200
    assert not capsys.readouterr().out


def test_logging_failures_cannot_fail_work(monkeypatch, observed):
    def fail(*args, **kwargs):
        raise OSError("unavailable")

    watch, _ = observed
    monkeypatch.setattr(memory, "print", fail, raising=False)
    with memory.phase("image"):
        assert watch.active
        monkeypatch.setattr(memory, "read_memory", fail)
    assert not watch.active
    with pytest.raises(ValueError, match="original error"):
        with memory.phase("image"):
            raise ValueError("original error")
    assert not watch.active


def test_telemetry_stays_off_without_readable_counters(monkeypatch, capsys):
    monkeypatch.setattr(memory, "_current", None)
    monkeypatch.setattr(memory, "read_memory", lambda: {})
    memory.start()
    with memory.phase("image"):
        assert memory._current is None
    assert "unavailable" in capsys.readouterr().out


@pytest.mark.parametrize("stop", ["complete", "disconnect", "head", "range"])
def test_streaming_zip_is_removed_at_wsgi_close(tmp_path, stop, observed):
    watch, _ = observed
    path = tmp_path / "temporary.zip"
    payload = bytes(range(256)) * 2048
    path.write_bytes(payload)
    original = tmp_path / "original.bin"
    original.write_bytes(b"keep")
    app = Flask(__name__)
    app.add_url_rule("/file", "file", lambda: studio._send_temp_zip(str(path), "result.zip"))
    client = app.test_client()
    with client.open("/file", method="HEAD" if stop == "head" else "GET", buffered=False,
                     headers={"Range": "bytes=4-23"} if stop == "range" else {}) as response:
        assert response.status_code == (206 if stop == "range" else 200)
        assert path.exists()
        if stop == "disconnect":
            first = next(iter(response.response))
            assert 0 < len(first) < len(payload) and payload.startswith(first)
        else:
            expected = b"" if stop == "head" else payload[4:24] if stop == "range" else payload
            assert b"".join(response.response) == expected
    assert not path.exists()
    assert original.read_bytes() == b"keep"
    assert not watch.active


def test_zip_setup_failure_removes_only_scratch(tmp_path, observed, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("could not start")

    path = tmp_path / "temp.zip"
    path.write_bytes(b"partial")
    monkeypatch.setattr(studio, "send_file", fail)
    with pytest.raises(OSError, match="could not start"):
        studio._send_temp_zip(str(path), "download.zip")
    assert not path.exists()
    assert not observed[0].active
