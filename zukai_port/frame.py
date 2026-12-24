# 【写し】図解スタジオ（zukai-tool）の generator.py のうち、使う所だけ。ここでは直さない。
# 直す時は図解スタジオの側を直し、python -X utf8 scripts/copy_zukai.py --write で写し直す（tests/test_zukai_port.py が照合する）。
import base64
from contextlib import closing
from io import BytesIO

from PIL import Image

from generator import _detect_background_color
from image_files import save_png_atomic
from image_memory import image_operation
from safe_images import open_image


EDIT_SIZE = (1536, 1024)  # gpt-image の横長サイズ（3:2）


def _pad_to_ratio(img: "Image.Image", ratio: float) -> tuple:
    """16:9 の画像を上下（または左右）の余白で ratio に広げる。戻り値は (canvas, box)。

    box は元画像が置かれた範囲で、編集結果をこの範囲に切り戻すと元の構図に揃う。
    """
    w, h = img.size
    with closing(img.convert("RGB")) as rgb:
        bg = _detect_background_color(rgb)
        if w / h > ratio:
            canvas_w, canvas_h = w, int(round(w / ratio))
        else:
            canvas_w, canvas_h = int(round(h * ratio)), h
        canvas = Image.new("RGB", (canvas_w, canvas_h), bg)
        left, top = (canvas_w - w) // 2, (canvas_h - h) // 2
        try:
            canvas.paste(rgb, (left, top))
        except BaseException:
            canvas.close()
            raise
    return canvas, (left, top, left + w, top + h)


@image_operation
def _prepare_edit_image(source_path):
    """Close the native pixel buffers before waiting for the remote API."""
    with closing(open_image(source_path)) as src:
        canvas, box = _pad_to_ratio(src, EDIT_SIZE[0] / EDIT_SIZE[1])
    with closing(canvas):
        canvas_size = canvas.size
        with closing(canvas.resize(EDIT_SIZE, Image.LANCZOS)) as sent, BytesIO() as buffer:
            sent.save(buffer, format="PNG")
            upload = buffer.getvalue()
    return upload, canvas_size, box


def _save_edit_response(result, canvas_size, box, output_path):
    """The caller (image_transport) already holds the pixel slot and has parsed the response."""
    datum = result.data[0] if result and result.data else None
    b64 = getattr(datum, "b64_json", None) if datum else None
    if not b64:
        return False
    with BytesIO(base64.b64decode(b64)) as decoded, closing(open_image(decoded)) as source:
        with closing(source.convert("RGB")) as rgb, closing(rgb.resize(canvas_size, Image.LANCZOS)) as resized:
            with closing(resized.crop(box)) as edited:
                save_png_atomic(edited, output_path)
    return True
