"""図解スタジオ（zukai-tool）の「要所の選び方・絵の設計・画像AIへの指示」を zukai_port/ へ写す。

使い方（この PC で、隣に zukai-tool がある時だけ）:
    python -X utf8 scripts/copy_zukai.py            # 写しと元が同じかを確かめる（変えない）
    python -X utf8 scripts/copy_zukai.py --write    # 写し直す

ロシア解体新書は「図解スタジオと同じ絵」が条件（2026-12-09）。似せて書き直すと少しずつ離れていくので、
元の文と関数をそのまま写し、変えるのは下の表に書いた所（部品の読み込み先・画面のボタンの名前・設定の名前）だけにする。
表の置き換えは、元に出てくる回数まで決めておく。図解スタジオの側が変わって合わなくなれば、ここで止まる。
写しの指紋（FINGERPRINTS）も残す。図解スタジオが隣に無い本番の検査でも、写しを手で書き換えたら分かる。
"""
import ast
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZUKAI = ROOT.parent / "zukai-tool"
PORT = ROOT / "zukai_port"
FINGERPRINTS = PORT / "fingerprints.json"

HEADER = '''# 【写し】図解スタジオ（zukai-tool）の {source} {what}。ここでは直さない。
# 直す時は図解スタジオの側を直し、python -X utf8 scripts/copy_zukai.py --write で写し直す（tests/test_zukai_port.py が照合する）。
'''

# 図解スタジオの画面にだけあるボタンの名前 → 素材スタジオの画面のボタンの名前
RETRY = ("少し待って「設定を直して作り直す」からもう一度お試しください。",
         "少し待って「残りの生成を再開」からもう一度お試しください。")

# ファイルを丸ごと写す物: (元, 写した先, [(元の文, 置き換える文, 出てくる回数)])
WHOLE = (
    ("extractor.py", "extractor.py", (
        ("import type_feedback\n", "from . import type_feedback\n", 1),
        ("from utils import claude_query, parse_json_object, parse_json_array\n",
         "from .bridge import claude_query, parse_json_object, parse_json_array\n", 1),
        # 素材スタジオの同じ名前の設定（原稿に沿った制作のAI）に引きずられないよう、名前を分ける
        ('os.environ.get("EXTRACTOR_MODEL", "")', 'os.environ.get("ZUKAI_EXTRACTOR_MODEL", "")', 1),
        (*RETRY, 1),
    )),
    ("prompter.py", "prompter.py", (
        ("from utils import claude_query, parse_json_array\n",
         "from .bridge import claude_query, parse_json_array\n", 1),
        ("from job_control import JobCancelled, check_cancel\n",
         "from .bridge import JobCancelled, check_cancel\n", 1),
        ('os.environ.get("PROMPTER_MODEL", "")', 'os.environ.get("ZUKAI_PROMPTER_MODEL", "")', 1),
        (*RETRY, 1),
    )),
    ("candidates.py", "candidates.py", (
        ("from generator import image_filename\n", "from .picture import image_filename\n", 1),
        ("from prompter import TYPE_LABELS\n", "from .prompter import TYPE_LABELS\n", 1),
    )),
    ("type_feedback.py", "type_feedback.py", ()),
)

# 一部だけ写す物: (元, 写した先, 先頭に置く文, 写す関数・定数の名前, 置き換え)
PARTS = (
    ("generator.py", "picture.py", "from typing import Optional\n",
     ("PHOTO_SIZE", "FALLBACK_NOTE", "image_filename", "_build_full_prompt"), ()),
    ("retype.py", "retype.py",
     "from . import prompter\nfrom .bridge import get_anthropic_client\n",
     ("RetypeError", "original_type", "design"), ()),
    ("image_edit.py", "edit_prompts.py", "",
     ("REMOVE_TEXT_PROMPT", "INSTRUCT_SUFFIX", "ADD_ICONS_PROMPT"), ()),
    # 手直しの枠取り：16:9 の絵を 3:2 に広げて渡し、返った絵を元の範囲に切り戻す（直すたびに中身が縮まない）
    ("generator.py", "frame.py",
     "import base64\nfrom contextlib import closing\nfrom io import BytesIO\n\nfrom PIL import Image\n\n"
     "import photo_mark\nfrom generator import _detect_background_color\nfrom image_files import save_png_atomic\n"
     "from image_memory import image_operation\nfrom safe_images import open_image\n",
     ("EDIT_SIZE", "_pad_to_ratio", "_prepare_edit_image", "_save_edit_response"),
     (("@edit_pixels\ndef _prepare_edit_image(", "@image_operation\ndef _prepare_edit_image(", 1),
      # 返った絵を保存する間の画像処理の枠は、呼ぶ側（image_transport）が持っている。ここでも取ると止まったままになる
      ('@edit_pixels\ndef _save_edit_response(response, canvas_size, box, output_path, photo):\n'
       '    """Read one response only after a pixel slot is available."""\n    result = response.parse()\n',
       'def _save_edit_response(result, canvas_size, box, output_path, photo):\n'
       '    """The caller (image_transport) already holds the pixel slot and has parsed the response."""\n', 1),
      ("_save_png(edited, output_path, photo=photo)", "save_png_atomic(edited, output_path, photo=photo)", 1))),
)


def _replaced(text, rules, source):
    for old, new, times in rules:
        found = text.count(old)
        if found != times:
            raise SystemExit(f"{source}: 「{old.strip()[:60]}」が {found} か所でした（{times} か所のはず）。表を直してください。")
        text = text.replace(old, new)
    return text


def _named(node):
    if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    return None


def _slices(text, names, source):
    lines = text.splitlines(keepends=True)
    found = {_named(node): node for node in ast.parse(text).body}
    missing = [name for name in names if name not in found]
    if missing:
        raise SystemExit(f"{source}: {'・'.join(missing)} が見つかりません。表を直してください。")
    parts = []
    for name in names:
        node = found[name]
        start = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
        parts.append("".join(lines[start - 1:node.end_lineno]).rstrip("\n") + "\n")
    out = parts[0]
    for before, after, name in zip(parts, parts[1:], names[1:]):
        both_plain = not any(isinstance(found[n], (ast.FunctionDef, ast.ClassDef)) for n in (name, names[names.index(name) - 1]))
        out += ("" if both_plain else "\n\n") + after
    return out


def build(zukai=ZUKAI):
    """写しの中身を作る。{写した先の名前: 中身}"""
    made = {}
    for source, target, rules in WHOLE:
        text = (zukai / source).read_text(encoding="utf-8")
        if text.startswith("#!"):
            text = text.split("\n", 1)[1]
        text = re.sub(r"(?m)^(# .*?)[ぁ-ん]+さんの", r"\1スタッフの", text)  # 説明の行にある人の名前は写さない
        made[target] = HEADER.format(source=source, what="と同じ中身") + _replaced(text, rules, source)
    for source, target, top, names, rules in PARTS:
        text = (zukai / source).read_text(encoding="utf-8")
        body = _replaced(_slices(text, names, source), rules, source)
        made[target] = HEADER.format(source=source, what="のうち、使う所だけ") + top + ("\n\n" if top else "\n") + body
    return made


def fingerprint(text):
    """改行の形（CRLF・LF）によらない、中身の印。"""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def main():
    if not (ZUKAI / "extractor.py").is_file():
        raise SystemExit("隣に zukai-tool がありません。")
    write = "--write" in sys.argv[1:]
    different = []
    for name, text in build().items():
        path = PORT / name
        now = path.read_text(encoding="utf-8") if path.is_file() else None
        if now == text:
            continue
        different.append(name)
        if write:
            PORT.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
    marks = json.dumps({name: fingerprint(text) for name, text in build().items()}, indent=1) + "\n"
    if not FINGERPRINTS.is_file() or FINGERPRINTS.read_text(encoding="utf-8") != marks:
        different.append(FINGERPRINTS.name)
        if write:
            FINGERPRINTS.write_text(marks, encoding="utf-8", newline="\n")
    if not different:
        print("写しは図解スタジオと同じです。")
    elif write:
        print("写し直しました: " + "・".join(different))
    else:
        raise SystemExit("図解スタジオと違う写しがあります: " + "・".join(different))


if __name__ == "__main__":
    main()
