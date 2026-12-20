from types import SimpleNamespace
import hashlib
import os
import threading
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


def test_write_protection_required_and_replacement_never_changes_frozen_image(tmp_path, monkeypatch):
    from image_files import new_version
    blob = directory(tmp_path, "local")
    original = blob.parents[1]/"images"/"one.png"
    m = SimpleNamespace(_deploy_guard=SimpleNamespace(lock=threading.RLock()))
    monkeypatch.setattr(os, "geteuid", lambda: original.stat().st_uid, raising=False)
    if os.name == "nt":
        monkeypatch.setattr(os, "fchmod", lambda *args: None, raising=False)
    monkeypatch.setattr(space, "write_protected", lambda p: False)
    assert not space.seal_pair(m, original, blob, blob.stem, time.time(), lambda: True)
    assert not original.samefile(blob)
    monkeypatch.setattr(space, "write_protected", lambda p: True)
    assert space.seal_pair(m, original, blob, blob.stem, time.time(), lambda: True)
    assert original.samefile(blob)
    with pytest.raises(OSError):
        with new_version(original) as f:
            f.write_bytes(b"partial")
            raise OSError("interruption")
    assert original.read_bytes() == blob.read_bytes() == b"source"
    with new_version(original) as f:
        f.write_bytes(b"edited")
    assert original.read_bytes() == b"edited" and blob.read_bytes() == b"source"
    assert not original.samefile(blob)
