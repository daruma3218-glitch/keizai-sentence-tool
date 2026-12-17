"""Exercise the multipart route and the real provider adapters, stopping at the network boundary."""
import base64
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

import app
import generator
import material_store as store
from test_materials import choose, make_job, studio


URL = "/api/material-jobs/sample/variant"
ASK = "市場の写真の右下にイラストを加えて。値札の数字はそのまま。"


def test_version_shows_photo_feature_and_actual_guard_state(studio, monkeypatch):
    client, _, _ = studio
    for state in (True, False):
        monkeypatch.setattr(app, "_deploy_guard", SimpleNamespace(intake_open=lambda: state), raising=False)
        info = client.get("/version").get_json()["material_studio"]
        assert info["intake_open"] is state and info["photo_edit"] and info["combine_images"]


def sample(fmt="JPEG", colour="orange", *, rotate=False):
    with Image.new("RGB", (96, 54), colour) as image, BytesIO() as buf:
        opts = {}
        if rotate:
            exif = image.getexif()
            exif[274], exif[270] = 6, "private-caption"
            opts["exif"] = exif
        image.save(buf, fmt, **opts)
        return buf.getvalue()


def form(**extra):
    return {"request_id": "photo-request-123456", "no": "1", "revision": "1", "kind": "photo_edit",
            "instruction": ASK, "image": (BytesIO(sample(rotate=True)), "元写真.jpg"), **extra}


@pytest.fixture
def job(studio, monkeypatch):
    client, headers, root = studio
    d, _, first = make_job(root)
    choose(d, first)
    monkeypatch.setattr(app, "resolve_channel_keys", lambda cfg: {"openai":"test", "gemini":"test"})
    return d, first, lambda **data: client.post(URL, data=data, headers=headers)


@pytest.mark.parametrize("provider", ["gpt-image", "nanobanana"])
@pytest.mark.parametrize("art", ["none", "candidate", "file"])
def test_photo_through_image_edit_adapters(job, monkeypatch, provider, art):
    d, first, post = job
    context = store.read(d / "material_context.json")
    context["profile"].update(provider=provider, allow_ai_realphoto=False,
                              character_ref="references/keizai_professor.png")
    store.save(d / "material_context.json", context)
    seen = []
    result = sample("PNG", "green")

    def openai(images, method, consume, **kwargs):
        images = kwargs["image"]
        seen.append((method, kwargs["prompt"], [im.read() for im in (images if isinstance(images, list) else [images])]))
        return consume(SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(result), url=None)]))

    def gemini(client, consume, **kwargs):
        *images, prompt = kwargs["contents"]
        seen.append(("edit", prompt, [im.inline_data.data for im in images]))
        return consume(SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(mime_type="image/png", data=result))]))

    monkeypatch.setattr(generator, "consume_openai_image", openai)
    monkeypatch.setattr(generator, "consume_gemini_image", gemini)

    def submit():
        extra = {}
        if art == "file":
            extra["combine_image"] = (BytesIO(sample("WEBP", "blue")), "絵.webp")
        if art == "candidate":
            extra.update(combine_no="1", combine_id=first["id"])
        return post(**form(**extra))

    response = submit()
    assert response.status_code == 200, (response.text, seen)
    lib = response.get_json()["library"]
    before, source, edited = lib["candidates"]["1"]
    assert lib["selections"] == {"1": first["id"]} and before == first
    assert (d / source["filename"]).read_bytes() == sample(rotate=True)
    assert edited["parent_id"] == source["id"] and edited["origin"] == "ai"
    assert edited["label"] == ("写真の加工案" if art == "none" else "組み合わせ案")
    if art == "candidate":
        assert edited["combined_with"] == first["id"]
    request = lib["requests"]["photo-request-123456"]
    assert request["requested_images"] == request["created_images"] == 1
    assert request["source_id"] == source["id"]
    method, prompt, inputs = seen[0]
    assert method == "edit" and ASK in prompt and "Variant A" not in prompt
    assert len(inputs) == (1 if art == "none" else 2)
    with Image.open(BytesIO(inputs[0])) as photo:
        assert photo.size == (54, 96) and not photo.getexif() and b"private-caption" not in inputs[0]
    if art != "none":
        assert "SECOND image" in prompt
        with Image.open(BytesIO(inputs[1])) as second:
            assert second.convert("RGB").getpixel((0, 0))[2] > 245
    assert submit().status_code == 200 and len(seen) == 1
    assert not list(d.glob(".variant-*"))


def test_failed_photo_keeps_original_and_concurrent_adoption(job, monkeypatch):
    d, first, post = job
    calls = []

    def fail(**kwargs):
        calls.append(kwargs["prompts"][0])
        choose(d, store.load_library(d)["candidates"]["1"][-1])
        return [{"success": False}]

    monkeypatch.setattr(generator, "run_parallel_generation", fail)
    assert post(**form()).status_code == 409
    assert post(**form()).status_code == 409
    lib = store.load_library(d)
    before, photo = lib["candidates"]["1"]
    assert before == first and photo["origin"] == "upload" and len(calls) == 1
    assert lib["selections"]["1"] == photo["id"]
    assert lib["requests"]["photo-request-123456"]["status"] == "failed"
    assert not list(d.glob(".variant-*"))


@pytest.mark.parametrize("case", ["blank", "invalid", "bad_art", "missing", "repeated", "both", "hidden", "count"])
def test_bad_inputs_never_trigger_image_generation(job, monkeypatch, case):
    d, first, post = job
    monkeypatch.setattr(generator, "run_parallel_generation", lambda **kw: pytest.fail("paid call"))
    data = form()
    if case == "blank":
        data["instruction"] = "  "
    elif case == "invalid":
        data["image"] = (BytesIO(b"invalid"), "pic.jpg")
    elif case == "bad_art":
        data["combine_image"] = (BytesIO(sample("GIF")), "pic.png")
    elif case == "repeated":
        data["combine_image"] = (BytesIO(sample(rotate=True)), "again.jpg")
    elif case == "count":
        data["count"] = "2"
    else:
        data.update(combine_no="2" if case == "missing" else "1", combine_id=first["id"])
        if case == "both":
            data["combine_image"] = (BytesIO(sample("PNG")), "other.png")
        if case == "hidden":
            lib = store.load_library(d)
            lib["selections"].clear()
            lib["hidden_candidates"][first["id"]] = True
            store.commit_library(d, lib, "fixture")
    assert post(**data).status_code == 409
    assert store.load_library(d)["candidates"]["1"] == [first]
    assert not list(d.glob(".variant-*"))


def test_plain_import_is_free_even_with_text(job, monkeypatch):
    d, first, post = job
    monkeypatch.setattr(generator, "run_parallel_generation", lambda **kw: pytest.fail("paid call"))
    response = post(**form(kind="upload"))
    assert response.status_code == 200
    lib = store.load_library(d)
    assert len(lib["candidates"]["1"]) == 2 and lib["selections"]["1"] == first["id"]
    assert lib["requests"]["photo-request-123456"]["requested_images"] == 0


def test_combination_tracks_both_sources_and_keeps_the_artwork(job, monkeypatch):
    d, first, post = job
    lib = store.load_library(d)
    lib["candidates"]["1"][0].update(web_source_url="https://example.org/base", attribution="A")
    path = d / "images" / "sample.png"
    with Image.new("RGBA", (32, 18), (100, 123, 234, 120)) as image:
        image.save(path)
    second = store.snapshot(d, lib, 2, path, "絵", {"web_source_url":"https://example.org/art",
                                                   "attribution":"B", "license":"CC BY"})
    store.commit_library(d, lib, "fixture")
    inputs = []

    def generate(**kw):
        inputs.append(kw["composition_reference"])
        (kw["output_dir"] / "1.png").write_bytes(sample("PNG", "green"))
        return [{"success": True, "filename": "1.png"}]

    monkeypatch.setattr(generator, "run_parallel_generation", generate)
    data = form(kind="edit", candidate_id=first["id"], combine_no="2", combine_id=second["id"])
    del data["image"]
    assert post(**data).status_code == 200
    with Image.open(BytesIO(inputs[0][0])) as art:
        assert art.getpixel((0, 0)) == (100, 123, 234, 120)
    lib = store.load_library(d)
    assert lib["candidates"]["2"] == [second]
    edited = lib["candidates"]["1"][-1]
    assert edited["web_source_url"] == "https://example.org/base"
    assert edited["attribution"] == "A / B / https://example.org/art" and edited["license"] == "CC BY"
    choose(d, edited)
    assert store.handoff(d)["rows"][0]["asset"]["combined_with"] == second["id"]
