"""Read-only review exports. Images travel inside the file, never through public URLs."""
from __future__ import annotations

import csv
import io
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageOps
from image_memory import image_slot

import material_store as store
from material_comments import export_lines
from safe_images import open_image

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADERS = ["番号", "画像プレビュー", "コメント", "スタジオのコメント", "原稿", "編集への指示", "状態", "表示", "章", "種類",
           "画像URL", "出典", "クレジット", "要修正メモ"]
STATUS = {"ok": "生成済み・未採用", "failed": "生成失敗", "pending": "未生成",
          "generating": "生成中", "skipped": "スキップ", "skip": "スキップ",
          "thinned": "間引き", "skipped_limit": "上限でスキップ", "hold": "前の素材を継続",
          "none": "素材なし"}
DISPLAY = {"image": "素材を切り替え", "hold": "前の素材を継続", "none": "素材なし"}
ROUTES = {"diagram": "図解", "illustration": "イラスト", "realphoto": "実写風",
          "web_photo": "Web写真", "chart": "グラフ", "map": "地図", "skip": "スキップ"}


def google_client_id():
    value = os.environ.get("GOOGLE_SHEETS_CLIENT_ID", "").strip()
    return value if re.fullmatch(r"[a-zA-Z0-9-]+\.apps\.googleusercontent\.com", value) else ""


def text(value):
    # XLSX/XML cannot contain these controls. All authored cells are literal text.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value if value is not None else ""))


def csv_text(value):
    value = text(value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


@dataclass
class ReviewScene:
    row: dict
    mode: str
    ids: list
    note: str
    preview: dict | None
    original: str
    status: str


def review_scenes(sources, library):
    """Resolve column G once per scene, without opening images or reading comments."""
    previous, chapter = False, None
    for row in sources:
        no = str(row["no"])
        if chapter != row.get("chapter_index", 0):
            previous = False
        chapter = row.get("chapter_index", 0)
        mode = store.display_mode(row, library)
        ids = store.selected_ids(library, no) if mode == "image" else []
        note = "" if ids else store.selected_edit_note(library, no, mode)
        visible = store.visible_candidates(library, no)
        preview = visible[-1] if visible else None
        # A hidden original must never reappear through the legacy file fallback.
        registered = library["candidates"].get(no)
        original = "" if registered else row.get("filename") or row.get("web_local_file") or ""
        has_image = bool(ids or preview or original)
        raw = row.get("status")
        if mode == "hold":
            status = "前の素材を継続" if previous else "継続元なし・要確認"
        elif mode == "none":
            previous = False
            if note:
                status = "素材なし・編集指示あり"
            else:
                status = "素材なし・候補あり" if has_image else STATUS.get(raw, "素材なし")
        else:
            previous = has_image
            if ids:
                status = "採用済み"
            elif preview:
                status = "候補あり・未採用"
            elif registered:
                status = "候補はすべて非表示・未採用"
            elif original and raw not in {"failed", "generating"}:
                status = "生成済み・未採用"
            else:
                status = STATUS.get(raw, raw or "未生成")
        yield ReviewScene(row, mode, ids, note, preview, original, status)


def review_rows(job_dir, origin="https://sozai.apprendre.jp", *, comments="all"):
    """All scenes, with adopted assets first and generated candidates clearly labelled."""
    d = Path(job_dir)
    with store.LOCK:
        library = store.load_library(d)
        discussions = export_lines(d, comments, library)
        sources = store.source_rows(d)
        rows, previous, chapter = [], None, None
        source_notes = store.source_notes(sources, library)
        for scene in review_scenes(sources, library):
            row, mode, ids, scene_note = scene.row, scene.mode, scene.ids, scene.note
            no = str(row["no"])
            if chapter != row.get("chapter_index", 0):
                previous = None
            chapter = row.get("chapter_index", 0)
            images = [store.candidate(library, no, cid) for cid in ids] or [scene.preview]
            for index, candidate in enumerate(images):
                path, image_url, source, credit, checksum = None, "", row.get("web_source_url", ""), row.get("attribution", ""), ""
                route = row.get("route", "")
                if mode == "none" and scene_note:
                    source = credit = route = ""
                elif candidate:
                    path = store.safe_path(d, candidate["filename"])
                    checksum = candidate["sha256"]
                    image_url = origin + "/materials/asset/" + quote(d.name, safe="") + "/" + quote(candidate["id"], safe="")
                    source, credit = candidate.get("web_source_url", source), candidate.get("attribution", credit)
                    route = candidate.get("route") or route
                elif scene.original:
                    filename = scene.original
                    path = store.safe_path(d / "images", filename)
                    image_url = origin + "/results/" + quote(d.name, safe="") + "/images/" + quote(filename, safe="")
                if mode == "hold":
                    if previous:
                        path, image_url, source, credit, checksum, route = previous
                    else:
                        path, image_url, checksum = None, "", ""
                elif mode == "none":
                    previous = None
                else:
                    previous = (path, image_url, source, credit, checksum, route) if path else None
                note = library["flags"].get(no) or source_notes.get(no, ("", ""))[1]
                # Pending previews keep their candidate notes unless the scene has its own directions.
                edit_note = scene_note or (library["edit_notes"].get(candidate["id"], "") if candidate and mode == "image" else "")
                number = store.image_number(row["no"], index)
                filename = store.adopted_filename(number, path, len(ids))
                # 書き出しで最初の番号を決めた回は、採用ZIPの画像と同じ番号で見せる（values の番号は、メモとの照らし合わせに使う）
                shown = str(library["table_start"] + int(row["no"]) - 1) + store.table_mark(index, len(ids)) if library.get("table_start") else number
                rows.append({"source_no": no, "adopted_filename": filename, "shown": shown,
                             "license": (candidate or {}).get("license", row.get("license", "")),
                             "values": [number, "", "", discussions.get(str(number), ""), row.get("sentence", ""), edit_note, scene.status,
                                         DISPLAY.get(mode, mode), row.get("chapter_title") or chapter,
                                         ROUTES.get(route, route),
                                         image_url, source, credit, note], "path": path, "sha256": checksum})
        context = store.read(d / "material_context.json", {}) or {}
        manifest = store.read(d / "manifest.json", {}) or {}
        state = store.read(d / "job.json", {}) or {}
    title, own_title = store.job_titles(context, manifest, state)
    return text("　".join(filter(None, (title, own_title))) or d.name), rows


def review_csv(job_dir, comments="all"):
    title, rows = review_rows(job_dir, comments=comments)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    # CSV cannot embed images; the preview cell explains the usable link column.
    writer.writerow(HEADERS)
    for row in rows:
        values = [row["shown"], *row["values"][1:]]
        values[1] = "画像URLから開く" if values[HEADERS.index("画像URL")] else ""
        writer.writerow([csv_text(value) for value in values])
    return title, ("\ufeff" + stream.getvalue()).encode("utf-8")


def extend_legacy_csv(job_dir, raw_csv, *, expand_adoptions=True):
    """Keep all existing columns/order, append review fields using current row state."""
    _, rows = review_rows(job_dir, comments="none")
    by_no = {}
    for row in rows:
        by_no.setdefault(row["source_no"], []).append(row)
    reader = csv.reader(io.StringIO(raw_csv.lstrip("\ufeff")))
    header = next(reader, [])
    no_index = next((header.index(key) for key in ("№", "番号", "No", "no") if key in header), None)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(header + ["画像URL", "生成・採用状態", "編集への指示", "要修正メモ", "コメント"])
    keys = ("画像URL", "状態", "編集への指示", "要修正メモ", "コメント")
    for existing in reader:
        no = existing[no_index] if no_index is not None and len(existing) > no_index else ""
        matches = by_no.get(no, [])
        for item in (matches if expand_adoptions else matches[:1]) or [None]:
            values = item["values"] if item else []
            fields = list(existing)
            if expand_adoptions and item and item["adopted_filename"]:
                fields[no_index] = values[0]
                updates = {"画像": item["adopted_filename"], "ソース": values[HEADERS.index("種類")],
                           "URL": values[HEADERS.index("出典")], "クレジット": values[HEADERS.index("クレジット")],
                           "ライセンス": item["license"], "エンジン": "", "URL種別": ""}
                for key, val in updates.items():
                    if key in header and header.index(key) < len(fields):
                        fields[header.index(key)] = val
            extra = [values[HEADERS.index(key)] for key in keys] if values else [""] * len(keys)
            writer.writerow([csv_text(value) for value in fields + extra])
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


# Bound input *before* load/getexif (PNG) and before full-frame copies.
_PREVIEW_PIXELS = 12_600_000
_PREVIEW_BYTES = 32 * 1024 * 1024


class _PreviewTooLarge(ValueError):
    pass


def _can_draft_jpeg(image):
    # Even sequential JPEGs may split components into separate scans. In that
    # case libjpeg can need full-resolution coefficients despite draft().
    if image.format != "JPEG" or image.info.get("progressive") or image.info.get("progression"):
        return False
    # Pillow stops after the first SOS header. Require all components in that
    # scan. If decoder/layout changes, fall back to the original pixel limit.
    stream = getattr(image, "fp", None)
    components = getattr(image, "layers", 0)
    if not stream or components not in (1, 3, 4):
        return False
    end = stream.tell()
    length = 6 + 2 * components
    if end < length + 2:
        return False
    try:
        stream.seek(end - length - 2)
        return stream.read(5) == b"\xff\xda\x00" + bytes((length, components))
    finally:
        stream.seek(end)


def _write_preview(path, target):
    if Path(path).stat().st_size > _PREVIEW_BYTES:
        raise _PreviewTooLarge
    with image_slot(), open_image(path) as image:
        if _can_draft_jpeg(image):
            image.draft(None, (256, 256))
        if image.width * image.height > _PREVIEW_PIXELS:
            raise _PreviewTooLarge
        # A quarter turn swaps the bounding box. Rotate only the small result.
        swap = image.getexif().get(274) in (5, 6, 7, 8)
        image.thumbnail((144, 256) if swap else (256, 144))
        ImageOps.exif_transpose(image, in_place=True)
        with image.convert("RGBA") as rgba, Image.new("RGB", rgba.size, "white") as preview:
            with rgba.getchannel("A") as alpha:
                preview.paste(rgba, mask=alpha)
            preview.save(target, format="PNG")


def write_workbook(job_dir, destination, comments="all", *, snapshot=None, scratch=None, strict=False):
    # openpyxl reads image paths during save. Keep only paths, never an open
    # file or PNG buffer for every row, and remove them even if save fails.
    with tempfile.TemporaryDirectory(prefix="review-preview-", dir=scratch) as folder:
        return _write_workbook(job_dir, destination, comments, Path(folder), snapshot=snapshot, strict=strict)


def _write_workbook(job_dir, destination, comments, folder, *, snapshot=None, strict=False):
    """Build the app's upload payload, decoding only one small preview at a time."""
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as SheetImage
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    title, rows = snapshot if snapshot is not None else review_rows(job_dir, comments=comments)
    if not rows:
        raise ValueError("書き出せる素材がまだありません")
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "素材レビュー"
    sheet.freeze_panes = "D2"
    sheet.sheet_view.showGridLines = False
    sheet.append(HEADERS)
    widths = [8, 38, 38, 52, 65, 45, 22, 22, 24, 14, 30, 30, 24, 35]
    note_column = HEADERS.index("編集への指示") + 1
    for column, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width
        cell = sheet.cell(1, column)
        cell.font = Font(name="Arial", bold=True, color="FFFFFF", size=11)
        cell.fill = PatternFill("solid", fgColor="28785C")
        cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 30
    continuation = None
    try:
        for index, row in enumerate(rows, 2):
            sheet.row_dimensions[index].height = 126
            for column, value in enumerate([row["shown"], *row["values"][1:]], 1):
                literal = text(value)
                # Excel truncates strings over 32,767 characters. Keep long conversations in this workbook.
                if column == HEADERS.index("スタジオのコメント") + 1 and len(literal.encode("utf-16-le")) > 65534:
                    if continuation is None:
                        continuation = workbook.create_sheet("コメントの続き")
                        continuation.append(["場面", "順番", "スタジオのコメント"])
                        continuation.column_dimensions["C"].width = 80
                    parts = [literal[n:n+16000] for n in range(0, len(literal), 16000)]
                    for number, part in enumerate(parts, 1):
                        continuation.append([str(row["shown"]), str(number), part])
                        detail = continuation.cell(continuation.max_row, 3)
                        detail.data_type = "s"
                        detail.alignment = Alignment(vertical="top", wrap_text=True)
                    literal = "全文は「コメントの続き」シートの場面 " + str(row["shown"]) + " をご覧ください。"
                cell = sheet.cell(index, column, literal)
                cell.data_type = "s"  # Manuscripts beginning with '=' are not formulas.
                if column == 1:
                    cell.number_format = "@"  # Google Sheets must keep e.g. 12-2 as an identifier.
                cell.font = Font(name="Arial", size=11, color="202B28")
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                cell.fill = PatternFill("solid", fgColor="FFF5CD" if column == 3 else "E8F1FB" if column == note_column and literal
                                        else ("F4F8F6" if index % 2 == 0 else "FFFFFF"))
            path = row["path"]
            if path:
                try:
                    if row["sha256"] and store.digest(path) != row["sha256"]:
                        raise ValueError("保存された候補と画像が一致しません")
                    target = folder / f"{index}.png"
                    _write_preview(path, target)
                    image = SheetImage(str(target))
                    image.anchor = "B" + str(index)
                    sheet.add_image(image)
                except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
                    if strict:
                        raise ValueError("再試行で画像を確認できませんでした。元の素材をご確認ください。") from exc
                    large = isinstance(exc, (_PreviewTooLarge, Image.DecompressionBombError))
                    reason = "画像が大きいためプレビューを省略しました。" if large else "画像を読み込めません。"
                    sheet.cell(index, 2, reason + "画像URLから確認してください。")
                    status_index = HEADERS.index("状態")
                    sheet.cell(index, status_index + 1, row["values"][status_index] + "・画像要確認")
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{len(rows) + 1}"
        workbook.properties.title = title + "｜素材レビュー"
        workbook.properties.description = "コメント列へ記入してください。書き出した時点の全場面と画像です。"
        workbook.save(destination)
    finally:
        workbook.close()
    return title, len(rows)
