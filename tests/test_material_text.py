"""画像の文字を打ち替えた結果の保存（2026-12-22）。AI は呼ばず、直した範囲の外は元の画像のまま残す。"""
import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import material_photo
import material_store as store
from test_edit_notes import HEADERS, appmod, sample  # noqa: F401

URL = "/api/material-jobs/sample"


def send(client, candidate, image, boxes, summary=None, **extra):
    data = io.BytesIO()
    image.save(data, "PNG")
    data.seek(0)
    lib = client.get(URL).get_json()["library"]
    body = {"kind": "text", "no": extra.pop("no", 1), "candidate_id": candidate["id"] if isinstance(candidate, dict) else candidate, "request_id": extra.pop("request_id", "r" * 32),
            "revision": lib["revision"], "count": 1, "boxes": boxes if isinstance(boxes, str) else json.dumps(boxes),
            "summary": json.dumps(summary or [{"mode": "type", "text": "18万円", "scale": 1, "color": ""}]), "image": (data, "text.png"), **extra}
    return client.post(URL + "/variant", data=body, headers=HEADERS, content_type="multipart/form-data")


def test_only_the_marked_area_changes_and_nothing_is_generated(sample, monkeypatch):
    d, client, first, *_ = sample
    first_id = first["id"] if isinstance(first, dict) else first
    client.post(URL + "/edit-note", json={"no": 1, "candidate_id": first_id, "note": "ゆっくり"}, headers=HEADERS)
    for name in ("generate_one", "refine_image", "generate_image"):
        if hasattr(appmod, name):
            monkeypatch.setattr(appmod, name, lambda *a, **k: pytest.fail("画像の生成を呼んだ"))
    drawn = Image.new("RGB", (640, 360), "yellow")  # 画面が範囲の外まで変えて送ってきても、
    response = send(client, first, drawn, [[100, 100, 200, 150]])
    lib = response.get_json()["library"]
    assert response.status_code == 200, response.get_json()
    request = lib["requests"]["r" * 32]
    assert request["status"] == "completed" and request["text_edits"][0]["text"] == "18万円" and request["requested_images"] == 0
    made = store.candidate(store.load_library(d), 1, request["candidate_id"])
    with Image.open(material_photo.candidate_path(d, made)) as image:
        assert image.size == (640, 360)
        assert image.convert("RGB").getpixel((150, 120)) == (255, 255, 0)
        assert image.convert("RGB").getpixel((99, 120)) == (255, 0, 0) and image.convert("RGB").getpixel((200, 120)) == (255, 0, 0)  # 範囲の外は元のまま
    assert made["parent_id"] == first_id and made["label"] == "文字を直した案"
    assert lib["selections"]["1"] == first_id  # 採用は人が決めるまで変わらない
    assert lib["edit_notes"] == {first_id: "ゆっくり", made["id"]: "ゆっくり"}


@pytest.mark.parametrize("boxes,summary", [("[]", None), ("こわれた", None), ([[1, 2, 3]], None), ([["a", 1, 2, 3]], None), ([[0, 0, 9, 9]], [{"mode": "paint"}])])
def test_broken_requests_are_refused(sample, boxes, summary):
    _, client, first, *_ = sample
    assert send(client, first, Image.new("RGB", (640, 360)), boxes, summary).status_code == 409


def test_other_sizes_and_missing_source_are_refused(sample):
    d, client, first, *_ = sample
    before = len(store.load_library(d)["candidates"]["1"])
    assert send(client, first, Image.new("RGB", (320, 180)), [[0, 0, 50, 50]]).status_code >= 400
    assert send(client, "c_missing", Image.new("RGB", (640, 360)), [[0, 0, 50, 50]], request_id="q" * 32).status_code >= 400
    assert len(store.load_library(d)["candidates"]["1"]) == before


def test_corrected_image_takes_the_place_of_the_one_it_came_from(sample):
    d, client, first, second, _ = sample
    first_id, second_id = (c["id"] if isinstance(c, dict) else c for c in (first, second))
    with store.LOCK:
        lib = store.load_library(d)
        lib["additional_selections"]["1"] = [second_id]
        store.commit_library(d, lib, "fixture")
    lib = send(client, second, Image.new("RGB", (640, 360), "yellow"), [[0, 0, 50, 50]]).get_json()["library"]
    made = lib["requests"]["r" * 32]["candidate_id"]
    response = client.post(URL + "/selection", headers=HEADERS, json={"revision": lib["revision"], "selection_revision": lib["selection_revision"], "no": 1,
                                                                      "action": "select", "candidate_id": made, "replace_id": second_id})
    assert store.selected_ids(store.load_library(d), 1) == [first_id, made], response.get_json()
