from types import SimpleNamespace
import hashlib
import os
import time

import pytest

import material_identity
import material_space as space
import material_store as store


def directory(root, name, data=b"source", invalid=False):
    d = root / "output" / name
    key = hashlib.sha256(data).hexdigest()
    (d / "images").mkdir(parents=True)
    (d / "material_assets").mkdir()
    file = d / "material_assets" / (key + ".png")
    file.write_bytes(b"different" if invalid else data)
    (d / "images" / "one.png").write_bytes(data)
    lib = store.load_library(d)
    lib["candidates"] = {"1": [{"filename": "material_assets/" + file.name, "sha256": key}]}
    store.save(d / "material_library.json", lib)
    for path in (file, d / "images" / "one.png"):
        os.utime(path, (1, 1))
    return file


def test_idle_only_and_no_links_to_originals(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    m = SimpleNamespace(OUTPUT_DIR=tmp_path/"output", OUTPUT_ROOT=tmp_path,
                        studio_operations=SimpleNamespace(running_count=lambda: 0),
                        _deploy_guard=SimpleNamespace(intake_open=lambda: True, writes=1, background=0))
    a = directory(tmp_path, "first")
    b = directory(tmp_path, "second")
    c = directory(tmp_path, "third", invalid=True)
    recent = directory(tmp_path, "z")
    os.utime(recent, (time.time(), time.time()))
    space.scan(m, lambda: False)
    assert not a.samefile(b)
    m._deploy_guard.writes = 0
    space.scan(m, lambda: True)
    assert not a.samefile(b)
    space.scan(m, lambda: False)
    assert a.samefile(b) and not c.samefile(b) and not recent.samefile(b)
    assert "linked=1" in capsys.readouterr().out
    original = b.parents[1] / "images" / "one.png"
    assert not original.samefile(b)
    original.write_bytes(b"new")
    assert a.read_bytes() == b.read_bytes() == b"source"
    space.scan(m, lambda: False)
    assert "linked=" not in capsys.readouterr().out
    assert c.read_bytes() == b"different"


def test_identity_is_stable_and_does_not_rotate_on_error(tmp_path):
    key = material_identity.public(tmp_path)
    assert key == material_identity.public(tmp_path) and len(key) == 64
    saved = tmp_path / ".material-vault-v1"
    saved.write_bytes(b"")
    with pytest.raises(ValueError):
        material_identity.public(tmp_path)
    saved.unlink()
    (tmp_path/"material_vault").mkdir()
    with pytest.raises(FileNotFoundError):
        material_identity.public(tmp_path)
