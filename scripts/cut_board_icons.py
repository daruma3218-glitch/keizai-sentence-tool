"""部品の絵のシート（白い地に、横4×縦3で12個）を1つずつ切り出し、背景を透明にして assets/board_icons/ に入れる。

使い方: python scripts/cut_board_icons.py シート.png 名前1,名前2,...（12個。入れない所は - ）[--open 名前] [--close]
絵は黒い線で閉じているので、外側の白だけを消せば、中の白（シャツ・皿）は残る。--open の絵は、囲まれた白も消す（天びんなど）。
--close は、胸から上の人物のシート用。体の下の端を黒い線で閉じる（閉じていないと、白い服まで透明になる）。
部品を足したら board_draw.JA に日本語の名前を書く。チャンネルの絵柄で描いた、文字の入らない絵だけを入れる。
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

OUT = Path(__file__).resolve().parent.parent / "assets" / "board_icons"


def label(mask) -> tuple:
    """つながっている所ごとに番号を付ける（8方向）。戻り値は (番号の絵, 数)。"""
    parent, runs, before = [0], [], []
    for y, row in enumerate(mask):
        change = np.flatnonzero(np.diff(np.concatenate([[0], row.astype(np.int8), [0]])))
        now = []
        for a, b in zip(change[::2], change[1::2]):
            mine = 0
            for c, d, n in before:
                if c <= b and a <= d:
                    while parent[n] != n:
                        n = parent[n]
                    if mine and mine != n:
                        parent[max(mine, n)] = min(mine, n)
                    mine = min(mine, n) if mine else n
            if not mine:
                mine = len(parent)
                parent.append(mine)
            now.append((a, b, mine))
        runs += [(y, a, b, n) for a, b, n in now]
        before = now
    out, order = np.zeros(mask.shape, int), {}
    for y, a, b, n in runs:
        while parent[n] != n:
            n = parent[n]
        out[y, a:b] = order.setdefault(n, len(order) + 1)
    return out, len(order)


def grow(mask, times):
    for _ in range(times):
        m = np.pad(mask, 1)
        mask = m[1:-1, 1:-1] | m[:-2, 1:-1] | m[2:, 1:-1] | m[1:-1, :-2] | m[1:-1, 2:]
    return mask


def cut(sheet, names, open_names=(), scale=2, cols=4, rows=3, close=False):
    with Image.open(sheet) as image:
        rgb = np.asarray(image.convert("RGB")).astype(np.int32)
    high, wide = rgb.shape[:2]
    white = rgb.min(axis=2) > 232
    if close:
        ink, count = label(~white)
        sizes = np.bincount(ink.ravel())
        for i in range(1, count + 1):
            if sizes[i] < high * wide * 0.005:
                continue
            ys, xs = np.nonzero(ink == i)
            low = ys.max()
            ends = xs[ys >= low - 12]
            rgb[low - 3:low + 2, ends.min():ends.max() + 1] = 20
        white = rgb.min(axis=2) > 232
    areas, _ = label(white)
    edge = set(np.unique(np.concatenate([areas[0], areas[-1], areas[:, 0], areas[:, -1]]))) - {0}
    outside = np.isin(areas, list(edge))
    parts, count = label(~outside)
    owner = np.zeros(count + 1, int)
    for i in range(1, count + 1):
        ys, xs = np.nonzero(parts == i)
        cy, cx = (ys.min() + ys.max()) / 2, (xs.min() + xs.max()) / 2
        owner[i] = 0 if len(ys) < 60 else 1 + min(rows - 1, int(cy / high * rows)) * cols + min(cols - 1, int(cx / wide * cols))
    cell = owner[parts]
    for i, name in enumerate(names, 1):
        if name == "-":
            continue
        mine = cell == i
        gone = ~mine | (white if name in open_names else False)
        ys, xs = np.nonzero(mine)
        y0, y1, x0, x1 = max(0, ys.min() - 3), ys.max() + 4, max(0, xs.min() - 3), xs.max() + 4
        near = grow(gone, 2) & ~gone  # 縁。白が混ざった分だけ透かす
        part, alpha = rgb[y0:y1, x0:x1].astype(float), np.where(gone, 0.0, 1.0)
        lum = rgb.min(axis=2) / 255
        alpha = np.where(near, np.clip((1 - lum) * 1.15, 0, 1), alpha)[y0:y1, x0:x1]
        solid = np.clip((part - (1 - alpha[..., None]) * 255) / np.maximum(alpha[..., None], 0.05), 0, 255)
        out = np.dstack([np.where(alpha[..., None] > 0, solid, 26), alpha * 255]).round().astype(np.uint8)
        icon = Image.fromarray(out)
        icon = icon.resize((icon.width * scale, icon.height * scale), Image.Resampling.LANCZOS)
        a = icon.getchannel("A").point(lambda v: max(0, min(255, round((v - 128) * 1.8 + 128))))
        icon = icon.convert("RGB").filter(ImageFilter.UnsharpMask(2.2, 90, 2)).convert("RGBA")
        icon.putalpha(a)
        OUT.mkdir(parents=True, exist_ok=True)
        icon = icon.quantize(160, method=Image.Quantize.FASTOCTREE)  # 平らな色の絵なので、色数を絞って軽くする
        icon.save(OUT / f"{name}.png", optimize=True)
        print(name, icon.size)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:]]
    opened = args[args.index("--open") + 1].split(",") if "--open" in args else ()
    cut(args[0], args[1].split(","), opened, close="--close" in args)
