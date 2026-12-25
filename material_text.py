"""画像の文字をその場で打ち替えた結果を、候補として保存する（2026-12-22・AI は使わない）。

画面（static/material_text.js）が描いた絵のうち、直した範囲だけを元の画像に重ねる。
範囲の外は元の画像の画素のままなので、文字を直しても絵のほかの部分は変わらない。
"""
import json

from PIL import Image, ImageOps

import material_photo
import photo_mark
from image_files import save_png_atomic
from image_memory import image_operation
from safe_images import open_image

LIMIT = 40
MODES = {"type": "打ち替え", "keep": "大きさ・色・位置", "erase": "消す"}


def parse(boxes, summary):
    """画面から届いた範囲と内容。形が違うものは受け取らない。"""
    try:
        boxes, summary = json.loads(boxes or ""), json.loads(summary or "[]")
        found = [tuple(int(v) for v in box) for box in boxes]
        texts = [{"mode": item["mode"], "text": str(item.get("text") or "")[:200],
                  "scale": round(float(item.get("scale", 1)), 2), "color": str(item.get("color") or "")[:9]}
                 for item in summary]
    except (TypeError, ValueError, KeyError, AttributeError):
        raise ValueError("直した範囲を読み取れませんでした。画面を読み込み直してください") from None
    if (not found or len(found) > LIMIT * 2 or len(texts) > LIMIT or any(len(box) != 4 for box in found)
            or any(item["mode"] not in MODES for item in texts)):
        raise ValueError("直した範囲を確認できませんでした。画面を読み込み直してください")
    return found, texts


@image_operation
def compose(source_path, drawn_path, boxes, target, photo=False):
    """元の画像に、直した範囲だけを重ねる。「イメージ」の印の所は、直した範囲に入っていても元のまま残す。photo は実写風か。"""
    with open_image(drawn_path) as drawn, open_image(source_path) as source:
        ImageOps.exif_transpose(source, in_place=True)
        if drawn.size != source.size:
            raise material_photo.PhotoError("元の画像と大きさが違います。画面を読み込み直してください。")
        mode = "RGBA" if "A" in source.getbands() or "transparency" in source.info else "RGB"
        width, height = source.size
        with source.convert(mode) as final, drawn.convert(mode) as layer:
            final.info.clear()
            for x0, y0, x1, y1 in boxes:
                box = (max(0, x0), max(0, y0), min(width, x1), min(height, y1))
                if box[0] < box[2] and box[1] < box[3]:
                    with layer.crop(box) as part:
                        final.paste(part, box)
            if photo_mark.present(source):
                box = photo_mark.place(source.size)
                with source.crop(box) as part:
                    final.paste(part, box)
            save_png_atomic(final, target, photo=photo)


def add(source_path, upload, boxes, output, photo=False):
    drawn = material_photo.save_upload(upload, output, "drawn")
    target = output / "text.png"
    compose(source_path, drawn, boxes, target, photo)
    return target
