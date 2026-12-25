"""Keep interrupted image writes away from completed/reusable image paths."""
from contextlib import closing
from contextlib import contextmanager
import errno
import hashlib
from io import BytesIO
from pathlib import Path
import shutil
import uuid

from PIL import Image
import photo_mark
from image_memory import image_operation
from safe_images import open_image

NO_SPACE = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
STORAGE_FULL = "画像の保存先に空き容量がありません"


@image_operation
def is_complete_image(path):
    try:
        with closing(open_image(path)) as image:
            image.verify()
        # JPEG verification alone does not decode the pixel stream.
        with closing(open_image(path)) as image:
            image.load()
        return True
    except (OSError, ValueError, SyntaxError):
        return False


def archive_incomplete_image(path, job_dir):
    """Preserve the exact incomplete bytes before a regeneration can replace it."""
    path = Path(path)
    with path.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    directory = Path(job_dir) / "images_recovery_originals"
    directory.mkdir(exist_ok=True)
    saved = directory / f"{path.stem}.{sha}{path.suffix}"
    if saved.exists():
        with saved.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise OSError(f"Incomplete-image archive does not match: {saved.name}")
        return saved
    temporary = saved.with_name(f".{saved.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copy2(path, temporary)
        with temporary.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise OSError(f"Image changed while archiving: {path.name}")
        temporary.replace(saved)
    finally:
        temporary.unlink(missing_ok=True)
    return saved


@contextmanager
def new_version(output_path):
    """All original-image edits replace a directory entry, never shared pixels."""
    output_path = Path(output_path)
    temporary = output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        yield temporary
        temporary.replace(output_path)
    finally:
        temporary.unlink(missing_ok=True)


def save_png_atomic(image, output_path, *, photo=False):
    """photo は AI の実写風。「イメージ」の印を入れてから保存するので、印の無い絵のファイルは、途中でも残らない。"""
    if photo:
        with closing(photo_mark.stamp(image)) as marked:
            return save_png_atomic(marked, output_path)
    with new_version(output_path) as temporary:
        image.save(temporary, format="PNG")


@image_operation
def without_mark(path):
    """画像AIに見せる絵。戻り値は (中身, 印があったか)。

    「イメージ」の印を見せると、AI が字まで描き写して、入れ直した印と二重になる。印の無い絵は、元の中身のまま渡す。
    """
    data = Path(path).read_bytes()
    try:
        with closing(open_image(BytesIO(data))) as image:
            if image.width * image.height > 20_000_000:  # 印の付いた絵は、いちばん大きくても1,700万画素ほど
                return data, False
            with photo_mark.unmarked(image) as plain, BytesIO() as clean:
                if plain is image:
                    return data, False
                plain.save(clean, format="PNG")
                return clean.getvalue(), True
    except (OSError, ValueError, SyntaxError):
        return data, False
