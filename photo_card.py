"""写真の場面に、名前と要点の札を付ける（2027-01-01・日本カラクリ経済学）。

「株価予想」で、番組の人が外で作り直した写真の場面は、ほとんどが、写真に「名前や年＋要点」の札を1枚重ねた物だった。
写真だけでは、だれの・何の写真かが伝わらないため。写真を見せて、札の言葉（1〜3行）と、顔や看板を隠さない置き場所を
AI に決めさせ、コードが正確な文字で重ねる。画像AIは使わないので、写真そのものは変わらない。

 - 数字と名前は、台本にある物だけ。無い物が入った行は外す。
 - 横長でない写真は、16:9 に入れる。縦の写真は、全体を見せて、余った所を同じ写真のぼかしで埋め、そこに札を置く。
 - 札の無い写真は images/{番号}_plain.* に残し、素材の画面で「札なしの写真」として選べる。
 - PHOTO_CARD=off で止まる（前と同じ、写真だけになる）。
"""
import base64
import io
import os
import re
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

import board_draw
import scene_plan
from image_files import new_version, open_image
from image_memory import image_operation

W, H = 1920, 1080
EDGE, FLOOR = 56, 952           # 画面の端からの余白と、札の下の端（下は字幕が重なる）
WIDE = 900                      # 札の幅の上限
ROWS = (("info", 44), ("name", 70), ("key", 76))  # 行の種類と字の大きさ。key は赤
LIMIT = 20                      # 1行の文字数の上限
PLACES = ("left_bottom", "right_bottom", "left_top")  # 右上は「イメージ」の印の場所なので使わない
PALE_RED = board_draw.RED

ASK_JA = """番組「日本カラクリ経済学」で、この写真に重ねる札を1枚決めます。視聴者が、だれの・何の写真で、何が大事かを一目で分かるようにする札です。

動画「{title}」
【台本】★がこの写真の場面
{script}

【写真の情報】{photo}

札は、次の3つのうち必要な物だけ（name か key のどちらかは必ず）。1つ{limit}字まで。短いほどよい。
- info：時期や肩書き（例の形「2005年の著書」「元○○ △△大学」）。小さい文字
- name：人・会社・場所・物の名前か、この場面の話題
- key：★の文でいちばん大事な一言。赤い文字。問いの文は、問いのまま書く
守ること：
- 数字・年・名前は、台本にある物だけ。計算しない。言い切っていないことを言い切らない。まだ言っていない答えを先に出さない。
- 人・会社・場所の名前は、写真に写っている物が本当にその人・その物だと言える時だけ name に書く。違う物やイメージの写真の時は、場面の話題を書く。
- 台本の文をそのまま写さない。3つで同じ言葉を繰り返さない。
place：札を置く所。札は画面の幅の4割・高さの3割ほどを覆う。人の顔と髪・手元・看板・商品が、その大きさの札に少しも隠れない所を
 left_bottom・right_bottom・left_top から選ぶ（どこでもよければ下。どこに置いても少し隠れる時は、顔から遠い方）。
keep：写真を横長に切る時に残す所。頭や看板が切れないように top・middle・bottom から選ぶ。
札が無くても伝わる場面（店や街の様子を見せるだけの文など）は、"none": true だけを返す。

次の JSON だけを返す：{{"info": "…", "name": "…", "key": "…", "place": "left_bottom", "keep": "top"}}"""


def enabled(style_lock_text: str) -> bool:
    return scene_plan.enabled(style_lock_text) and os.environ.get("PHOTO_CARD", "on").strip().lower() not in ("off", "0", "false")


def clean(answer: dict, source: str):
    """AI の答えを、札に書ける形にそろえる。書く物が無ければ None。"""
    if not isinstance(answer, dict) or answer.get("none"):
        return None
    rows, seen = [], ""
    for kind, _ in ROWS:
        text = re.sub(r"\s+", " ", str(answer.get(kind) or "")).strip().strip("「」*").strip()
        if text and len(text) <= LIMIT + 2 and text not in seen and not scene_plan.not_in_script(text, source):
            rows.append([kind, text])
            seen += text + "／"
    if not any(kind != "info" for kind, _ in rows):
        return None
    return {"rows": rows, "place": answer.get("place") if answer.get("place") in PLACES else "",
            "keep": answer.get("keep") if answer.get("keep") in ("top", "middle", "bottom") else "top"}


def ask(client, path, row: dict, script: list, title: str, model: str, effort: str = "medium"):
    """写真を見せて、札の言葉と置き場所を決めてもらう。"""
    from utils import parse_json_object
    with open_image(path) as image, io.BytesIO() as out:
        small = image.convert("RGB")
        small.thumbnail((1024, 1024))
        small.save(out, format="JPEG", quality=82)
        data = base64.standard_b64encode(out.getvalue()).decode("ascii")
    window = scene_plan.script_window(script, [row])
    about = "、".join(str(row.get(k)) for k in ("web_topic", "web_source_title", "web_note") if row.get(k)) or "AIが作ったイメージの写真"
    response = client.messages.create(
        model=model, max_tokens=500, system="あなたは経済番組の画面を作るディレクターです。JSON オブジェクトだけを返します。",
        timeout=180, effort=effort, workload="assets_plan",
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
            {"type": "text", "text": ASK_JA.format(title=title, script=window, photo=about[:300], limit=LIMIT)}]}])
    return clean(parse_json_object(response.content[0].text), window + "\n" + title)


def _card(rows: list, width: float = WIDE):
    """札の絵（2倍の大きさ・外側は透明）。"""
    s, pad, gap = board_draw.S, 38, 16
    made = []
    for kind, text in rows:
        size = dict(ROWS)[kind]
        style = board_draw._Style(PALE_RED if kind == "key" else board_draw.INK)
        size, lines = board_draw._fit(text, width - 2 * pad, 10_000, size, style, 2)
        made.append((size, lines, style, max(board_draw._width(line, size, style) for line in lines)))
    wide = max(m[3] for m in made) + 2 * pad
    high = sum(size + size * board_draw.LEADING * (len(lines) - 1) for size, lines, _, _ in made) + gap * (len(made) - 1) + 2 * pad - 6
    image = Image.new("RGBA", (round(wide * s), round(high * s)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, image.width - 1, image.height - 1], radius=24 * s, fill=(*board_draw.CREAM, 255),
                           outline=(*board_draw.INK, 255), width=6 * s)
    y = pad - 4
    for size, lines, style, _ in made:
        for line in lines:
            x = (wide - board_draw._width(line, size, style)) / 2
            for text, scale, color in style.runs(line):
                font = board_draw._font(size * scale * s)
                draw.text((x * s, (y + size * 0.88) * s), text, font=font, fill=(*color, 255), anchor="ls",
                          stroke_width=round(size * s * 0.022), stroke_fill=(*color, 255))
                x += font.getlength(text) / s
            y += size * board_draw.LEADING
        y += gap - size * (board_draw.LEADING - 1)
    return image


def _framed(photo, keep: str):
    """写真を 16:9 に入れる。戻り値は (絵, 札を置ける余白の幅)。余白は、縦の写真の左にできる。"""
    ratio = photo.width / photo.height
    if abs(ratio - W / H) < 0.02:
        return photo.convert("RGB"), 0  # 印の入った AI の写真は、大きさも中身も変えない
    if ratio >= 1.25:
        if ratio > W / H:
            size = (round(photo.height * W / H), photo.height)
            left, top = (photo.width - size[0]) // 2, 0
        else:
            size = (photo.width, round(photo.width * H / W))
            left, top = 0, round((photo.height - size[1]) * {"top": 0.12, "middle": 0.5, "bottom": 0.9}[keep])
        with photo.crop((left, top, left + size[0], top + size[1])) as part:
            return part.convert("RGB").resize((W, H), Image.Resampling.LANCZOS), 0
    wide = round(H * ratio)
    back = photo.convert("RGB").resize((W, round(W / ratio)), Image.Resampling.BILINEAR)
    back = back.crop((0, (back.height - H) // 2, W, (back.height - H) // 2 + H)).filter(ImageFilter.GaussianBlur(38))
    back = Image.blend(back, Image.new("RGB", back.size, (225, 220, 210)), 0.28)
    left = W - wide - EDGE
    with photo.convert("RGB").resize((wide, H), Image.Resampling.LANCZOS) as whole:
        back.paste(whole, (left, 0))
    return back, left


def _busy(image, box) -> float:
    """その範囲の細かさと、肌の色の多さ（大きいほど、隠したくない物がありそう）。"""
    import numpy as np
    with image.crop(box).resize((96, 54), Image.Resampling.BILINEAR) as part:
        rgb = np.asarray(part, dtype=np.float32)
        ycc = np.asarray(part.convert("YCbCr"), dtype=np.float32)
    gray = rgb.mean(axis=2)
    detail = np.abs(np.diff(gray, axis=0)).mean() + np.abs(np.diff(gray, axis=1)).mean()
    skin = ((ycc[..., 1] > 80) & (ycc[..., 1] < 125) & (ycc[..., 2] > 136) & (ycc[..., 2] < 172)).mean()
    return float(detail + 40 * skin)


@image_operation
def compose(source, target, card: dict) -> None:
    """写真に札を重ねて target に保存する。"""
    with open_image(source) as photo:
        image, room = _framed(photo, card.get("keep") or "top")
    unit = image.height / H
    label = _card(card["rows"], min(WIDE, room - 2 * EDGE) if room >= 560 else WIDE)
    wide, high = round(label.width / board_draw.S * unit), round(label.height / board_draw.S * unit)
    label = label.resize((wide, high), Image.Resampling.LANCZOS)
    edge, floor = round(EDGE * unit), round(FLOOR * unit)
    spots = {"left_bottom": (edge, floor - high), "right_bottom": (image.width - edge - wide, floor - high), "left_top": (edge, edge)}
    if room:
        x, y = max(edge, (room - wide) // 2), (image.height - high) // 2
    else:
        place = card.get("place") or min(PLACES, key=lambda p: _busy(image, (*spots[p], spots[p][0] + wide, spots[p][1] + high)) + 4 * (p == "left_top"))
        x, y = spots[place]
    image.paste(label, (x, y), label)
    with new_version(target) as temporary:
        if Path(target).suffix.lower() in (".jpg", ".jpeg"):
            image.save(temporary, format="JPEG", quality=93, subsampling=0)
        else:
            image.save(temporary, format="PNG")
    image.close()


def put(images_dir, filename: str, card: dict) -> dict:
    """images/{filename} に札を重ねる。元の写真は {番号}_plain に残す。戻り値は場面の記録に足す分。"""
    main = Path(images_dir) / filename
    plain = main.with_name(f"{main.stem}_plain{main.suffix}")
    shutil.copy2(main, plain)
    compose(plain, main, card)
    return {"photo_card": {**card, "plain": plain.name, "bytes": main.stat().st_size}}


def has(row: dict, images_dir) -> bool:
    """いまの画像に、札が付いているか（描き直しや差し替えで、札の無い画像に変わっていれば False）。"""
    card, path = (row or {}).get("photo_card"), Path(images_dir) / str((row or {}).get("filename") or "")
    return bool(isinstance(card, dict) and card.get("rows") and path.is_file() and path.stat().st_size == card.get("bytes"))
