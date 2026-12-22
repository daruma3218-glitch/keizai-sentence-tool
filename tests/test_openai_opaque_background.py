"""GPT Image には必ず不透明の背景を頼む（2026-12-22）。

背景を指定しないと auto になり、図解が透明の画像で返ることがある。保存で透明を外すと黒い背景になっていた。
新規・参照画像つき・数字カードの描き直しの3つの呼び出しすべてで指定する。
"""
import base64
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

import chart_restyle
import generator


def _png():
    out = BytesIO()
    Image.new("RGB", (32, 18), "white").save(out, "PNG")
    return out.getvalue()


class _Images:
    def __init__(self):
        self.calls = []

    def _answer(self, name, kwargs):
        self.calls.append((name, kwargs))
        return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(_png()).decode())])

    def edit(self, **kwargs):
        return self._answer("edit", kwargs)

    def generate(self, **kwargs):
        return self._answer("generate", kwargs)


@pytest.mark.parametrize("reference, method", [(None, "generate"), (_png(), "edit")])
def test_new_and_reference_images_ask_for_an_opaque_background(tmp_path, reference, method):
    images = _Images()
    ok, error = generator._sync_generate_image_openai(
        SimpleNamespace(images=images), "x", tmp_path / "out.png", reference_bytes=reference)
    assert ok, error
    assert [(name, kw["background"]) for name, kw in images.calls] == [(method, "opaque")]


def test_number_card_redraw_asks_for_an_opaque_background(tmp_path):
    chart = tmp_path / "chart.png"
    chart.write_bytes(_png())
    images = _Images()
    ok, error = chart_restyle.redraw_chart(SimpleNamespace(images=images), chart, tmp_path / "out.png",
                                           model="gpt-image-2.6-flare", quality="high")
    assert ok, error
    assert images.calls[0][1]["background"] == "opaque"
