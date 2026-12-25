"""Photo inputs for material edits. Preserve the original and send only oriented pixels to the image model."""
from contextlib import nullcontext
from pathlib import Path

from io import BytesIO

from PIL import Image, ImageOps

import material_store as store
import photo_mark
from image_files import save_png_atomic
from image_memory import image_operation
from safe_images import open_image

# Do not inherit an unrelated web source from the sentence's original image.
UPLOAD_METADATA = {"origin": "upload", "web_source_url": "", "attribution": "", "license": ""}
EDIT_SIDE = 2048  # 画像AIへ渡す写しの、長い辺の上限


class PhotoError(ValueError):
    """Safe to show to the editor."""


def save_upload(upload, directory, stem):
    if not upload:
        raise PhotoError("画像を選んでください。")
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in store.EXTENSIONS:
        raise PhotoError("PNG・JPEG・WebPの画像を選んでください。")
    path = directory / (stem + ext)
    upload.save(path)
    return path


def _pixel_mode(image):
    """透ける所を持つ絵か。色数を絞った PNG は、透明の情報が色の一覧の側に付く。"""
    return "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"


def _screen_colors(image):
    """色の情報（ICC）を捨てる前に、画面で見える色（sRGB）へ直す。

    iPhone の写真などは広い色の範囲で記録されていて、情報だけを捨てると色があせて見える。直せない時は元のまま。
    """
    profile = image.info.get("icc_profile")
    if not profile:
        return image
    try:
        from PIL import ImageCms
        source = image if image.mode in ("RGB", "RGBA", "CMYK") else image.convert(_pixel_mode(image))
        return ImageCms.profileToProfile(source, ImageCms.ImageCmsProfile(BytesIO(profile)), ImageCms.createProfile("sRGB"),
                                         outputMode="RGBA" if source.mode == "RGBA" else "RGB")
    except Exception:  # 壊れた色の情報・部品の無い環境。色だけの問題なので、加工は止めない
        return image


@image_operation
def edit_copy(path, directory, stem):
    """Bound decoding and strip metadata (including GPS) from both AI inputs. Keep transparent illustrations."""
    try:
        with open_image(path) as image:
            if image.format not in ("PNG", "JPEG", "WEBP") or getattr(image, "is_animated", False):
                raise PhotoError("加工にはPNG・JPEG・WebPの静止画を選んでください。")
            if image.width * image.height > 20_000_000:
                raise PhotoError("加工には2,000万画素以下の画像を選んでください。")
            # Decode before any paid work. The original can be a portrait phone photo.
            photo = image.format == "JPEG"
            # 「イメージ」の印は、縮めると見分けられず、外せなくなる。外してから縮め、その大きさの印を入れ直す
            shrinks = image.format == "PNG" and max(image.size) > EDIT_SIDE
            with photo_mark.unmarked(image) if shrinks else nullcontext(image) as plain:
                plain.thumbnail((EDIT_SIDE, EDIT_SIDE), Image.Resampling.LANCZOS)
                ImageOps.exif_transpose(plain, in_place=True)
                pixels = _screen_colors(plain).convert(_pixel_mode(plain))
                if plain is not image:
                    pixels = photo_mark.stamp(pixels)
    except PhotoError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise PhotoError("加工用の画像を読み込めません。別の画像を選んでください。") from exc
    with pixels:
        pixels.info.clear()
        target = directory / (stem + (".jpg" if photo else ".png"))
        pixels.save(target, quality=95)
    return target


@image_operation
def mirror(source_path, target, photo=False):
    """左右を反転する。「イメージ」の印は外して反転し、右上に入れ直す（裏返しの字を左に残さない）。photo は実写風か。"""
    with open_image(source_path) as image:
        ImageOps.exif_transpose(image, in_place=True)  # 横向きで記録されたスマホの写真も、見えているとおりに反転する
        with photo_mark.unmarked(image) as plain, ImageOps.mirror(plain) as mirrored:
            save_png_atomic(mirrored, target, photo=photo or plain is not image)


def candidate_path(directory, candidate):
    path = store.safe_path(directory, candidate["filename"])
    if not path.is_file() or store.digest(path) != candidate["sha256"]:
        raise PhotoError("指定した画像を確認できません。素材を読み込み直してください。")
    return path


def credits(source, other):
    """Keep a single clickable source, plus both credits when two sourced images are combined."""
    first = source.get("web_source_url", "")
    second = other.get("web_source_url", "")

    def joined(*items):
        return " / ".join(dict.fromkeys(item for item in items if item))

    return {"web_source_url": first or second,
            "attribution": joined(source.get("attribution"), other.get("attribution"),
                                  second if first and second != first else ""),
            "license": joined(source.get("license"), other.get("license"))}
