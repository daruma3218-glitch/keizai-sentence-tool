"""ロシアの実写風。画像APIの呼出条件と保存結果をネットワークなしで確認する。"""
import asyncio
import base64
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

import generator
import photo_mark
import zukai_style


@pytest.mark.parametrize("provider", ["nanobanana", "gpt-image"])
@pytest.mark.parametrize("channel,preset", [("roshia", "flat_infographic"), ("russia", zukai_style.PRESET)])
def test_russian_photos_fill_frame_without_affecting_diagrams(tmp_path, monkeypatch, provider, channel, preset):
    import openai
    with BytesIO() as buf, Image.new("RGB", (960, 640), "white") as im:
        im.paste("red", (0, 50, 960, 590))
        im.save(buf, format="PNG")
        png = buf.getvalue()
    seen = {}

    def reply(**kwargs):
        prompt = kwargs.get("prompt") or kwargs["contents"]
        seen["photo" if "one continuous photograph" in prompt else "diagram"] = kwargs
        if "size" in kwargs:
            return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(png))])
        return SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=png, mime_type="image/png"))])

    monkeypatch.setattr(openai, "OpenAI", lambda **_: SimpleNamespace(images=SimpleNamespace(generate=reply)))
    monkeypatch.setattr(generator.genai, "Client", lambda **_: SimpleNamespace(models=SimpleNamespace(generate_content=reply)))
    gen = generator.ParallelImageGenerator(provider, openai_api_key="offline", gemini_api_key="offline",
                                           channel_id=channel, style_preset=preset)
    results = asyncio.run(gen.generate_all([{"index": 1, "type": "realphoto", "prompt": "street"},
                                           {"index": 2, "type": "diagram", "prompt": "diagram"}], tmp_path))
    assert all(row["success"] for row in results), results
    if provider == "gpt-image":
        assert seen["photo"]["size"] == "1536x864"
        assert seen["diagram"]["size"] == "1536x1024"
    else:
        assert seen["photo"]["config"].image_config.aspect_ratio == "16:9"
        assert seen["diagram"]["config"].image_config is None
    assert "10% padding" not in (seen["photo"].get("prompt") or seen["photo"]["contents"])
    with Image.open(tmp_path / "1.png") as photo, Image.open(tmp_path / "2.png") as diagram:
        assert photo.size == (960, 540) and photo_mark.present(photo)
        with photo_mark.unmarked(photo) as plain:
            assert all(low >= red - 5 and high <= red + 5 for (low, high), red in zip(plain.getextrema(), (255, 0, 0)))
        assert diagram.size == (1138, 640) and not photo_mark.present(diagram)


def test_other_channel_keeps_its_settings(tmp_path, monkeypatch):
    seen = {}

    def observe(client, prompt, output_path, **kwargs):
        seen.update(kwargs)
        return True, ""

    monkeypatch.setattr(generator, "_sync_generate_image_openai", observe)
    gen = generator.ParallelImageGenerator("gpt-image", openai_api_key="offline", channel_id="default")
    asyncio.run(gen.generate_all([{"index": 1, "type": "realphoto", "prompt": "street"}], tmp_path))
    assert (seen["size"], seen["fill"]) == ("1536x1024", "pad")


@pytest.mark.parametrize("size", [(1536, 864), (1536, 1024), (2048, 1024), (1376, 768)])
def test_output_ratio_is_exact_for_odd_provider_dimensions(tmp_path, size):
    with BytesIO() as buf, Image.new("RGB", size, "white") as im:
        im.save(buf, "PNG")
        generator._save_as_16_9(buf.getvalue(), tmp_path / "photo.png", fill="photo")
    with Image.open(tmp_path / "photo.png") as im:
        assert im.width * 9 == im.height * 16
        assert im.width <= size[0] and im.height <= size[1]
