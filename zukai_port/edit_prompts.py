# 【写し】図解スタジオ（zukai-tool）の image_edit.py のうち、使う所だけ。ここでは直さない。
# 直す時は図解スタジオの側を直し、python -X utf8 scripts/copy_zukai.py --write で写し直す（tests/test_zukai_port.py が照合する）。

REMOVE_TEXT_PROMPT = (
    "Remove every piece of text from this image: letters, words, numbers, labels, captions, "
    "signage text and watermarks, in any language. Do not change anything else. Keep the composition, "
    "objects, people, icons, arrows, colors, lighting and style exactly the same, and fill the areas "
    "where text was removed naturally, as if the text had never been there."
)
INSTRUCT_SUFFIX = (
    "\n\nOnly change what is requested above. Keep everything else in the image exactly the same: "
    "composition, style, colors, other objects and any existing text that is not mentioned."
)
ADD_ICONS_PROMPT = (
    "Add one small, appropriate pictogram inside each existing content box in this diagram. "
    "Choose each icon to explain that box's existing text or meaning, and keep all icons in a "
    "consistent style that matches the original image. Use available empty space without "
    "covering or changing any text. Preserve every existing word, number, box, arrow, connection, "
    "color and the overall layout. Do not add new boxes, labels, facts, national flags or logos. "
    "Keep useful existing icons; do not duplicate them. If a box has no room for an icon, "
    "leave that box unchanged rather than obscuring its content."
)
