"""別の場面の画像をこの場面の候補に入れる（2026-12-09 さゆみさん「16で作った画像を35で使いたい」「26と28を並べたい」）。

- 画像代はかからない（画像生成を呼ばない・requested_images は0）
- 元の場面の候補・採用はそのまま。入れた画像はこの場面の新しい候補で、採用・2枚目・ZIP に使える
- 同じ場面・無い場面・無い候補は受け付けない
"""
import io
import json
import sys
import zipfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import material_store as store  # noqa: E402
from test_materials import studio, make_job  # noqa: E402,F401


def add_scene_image(d, no, color):
    lib = store.load_library(d)
    path = d / "images" / f"scene{no}.png"
    Image.new("RGB", (32, 18), color).save(path)
    candidate = store.snapshot(d, lib, no, path, "生成した素材", {"route": "illustration"})
    store.commit_library(d, lib, "fixture")
    return candidate


def reuse(client, headers, d, no, source_no, candidate_id, request_id):
    body = {"request_id": request_id, "no": str(no), "kind": "reuse", "source_no": str(source_no),
            "candidate_id": candidate_id, "revision": str(store.load_library(d)["revision"]), "count": "1"}
    return client.post("/api/material-jobs/sample/variant", data=body, headers=headers)


def test_reuse_copies_another_scene_image_without_generation(studio, monkeypatch):
    import generator
    client, headers, root = studio
    d, _, first = make_job(root)
    monkeypatch.setattr(generator, "run_parallel_generation",
                        lambda **kwargs: (_ for _ in ()).throw(AssertionError("画像生成を呼ばない")))
    store.selection_change(d, {"revision": store.load_library(d)["revision"], "no": 1,
                               "action": "select", "candidate_id": first["id"]})
    response = reuse(client, headers, d, 3, 1, first["id"], "reuse-scene-1-into-3")
    assert response.status_code == 200, response.text
    lib = store.load_library(d)
    added = lib["candidates"]["3"][-1]
    assert added["label"] == "場面1の画像"
    assert added["origin"] == "reuse" and added["reused_from_no"] == "1" and added["parent_id"] == first["id"]
    assert added["sha256"] == first["sha256"] and added["id"] != first["id"]
    assert added["route"] == first.get("route", added["route"])
    assert lib["requests"]["reuse-scene-1-into-3"]["requested_images"] == 0
    # 元の場面はそのまま
    assert [c["id"] for c in lib["candidates"]["1"]] == [first["id"]]
    assert lib["selections"]["1"] == first["id"]
    # 同じ操作番号は二度動かない
    assert reuse(client, headers, d, 3, 1, first["id"], "reuse-scene-1-into-3").status_code == 200
    assert len(store.load_library(d)["candidates"]["3"]) == 1


def test_two_reused_images_can_be_adopted_in_order_and_exported(studio):
    client, headers, root = studio
    d, _, first = make_job(root)
    second = add_scene_image(d, 2, "red")
    assert reuse(client, headers, d, 3, 1, first["id"], "reuse-a-into-3-xxxxxx").status_code == 200
    assert reuse(client, headers, d, 3, 2, second["id"], "reuse-b-into-3-xxxxxx").status_code == 200
    lib = store.load_library(d)
    a, b = lib["candidates"]["3"]
    assert [a["label"], b["label"]] == ["場面1の画像", "場面2の画像"]
    store.selection_change(d, {"revision": lib["revision"], "no": 3, "action": "image"})
    lib = store.load_library(d)
    store.selection_change(d, {"revision": lib["revision"], "no": 3, "action": "select", "candidate_id": a["id"]})
    lib = store.load_library(d)
    store.selection_change(d, {"revision": lib["revision"], "no": 3, "action": "append", "candidate_id": b["id"]})
    assert store.selected_ids(store.load_library(d), 3) == [a["id"], b["id"]]
    response = client.get("/materials/jobs/sample/download")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        handoff = json.loads(archive.read("material-handoff.json"))
        row = next(r for r in handoff["rows"] if str(r["no"]) == "3")
        names = [item["asset"]["archive_filename"] for item in row["image_sequence"]]
        assert len(names) == 2 and all(name in archive.namelist() for name in names)


def test_reuse_rejects_same_scene_missing_scene_and_missing_candidate(studio):
    client, headers, root = studio
    d, _, first = make_job(root)
    assert reuse(client, headers, d, 1, 1, first["id"], "reuse-same-scene-xxxxx").status_code == 409
    assert reuse(client, headers, d, 3, 9, first["id"], "reuse-missing-scene-xx").status_code == 409
    assert reuse(client, headers, d, 3, 2, first["id"], "reuse-missing-candidat").status_code == 409
    assert reuse(client, headers, d, 3, "", first["id"], "reuse-no-source-xxxxxx").status_code == 409
    assert store.load_library(d)["candidates"].get("3", []) == []


def test_reuse_button_is_offered_on_every_channel(studio):
    client, headers, root = studio
    make_job(root, channel="economy")
    page = client.get("/materials/jobs/sample").text
    assert 'id="reuse-field"' in page and 'id="reuse-scene"' in page
