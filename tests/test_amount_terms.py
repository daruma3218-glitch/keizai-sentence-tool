"""図に入れてよい語の抜き出しが、金額や数を途中から拾わないこと（2026-12-22）。

「4万4,659円」を「4,659円」と拾い、図解に誤った金額が出ていた。
"""
import pytest

import app
from prompter import _auto_extract_terms


@pytest.mark.parametrize("text, expected", [
    ("一人暮らしの食料品は月4万4,659円です", ["4万4,659円"]),
    ("3万8,000円に上がりました", ["3万8,000円"]),
    ("2兆5,300億円の税収", ["2兆5,300億円"]),
    ("1億2,000万円の家", ["1億2,000万円"]),
    ("12兆3456億円の予算", ["12兆3456億円"]),
    ("1兆530億ドルの規模", ["1兆530億ドル"]),
    ("1万2千人と65万8千人", ["1万2千人", "65万8千人"]),
    ("2千億円の減収", ["2千億円"]),
    ("３万８，０００円の負担", ["３万８，０００円"]),
    ("3〜4万円の差", ["3〜4万円"]),
    ("1ドル155円50銭", ["1ドル", "155円50銭"]),
    ("1万2000年前の話", ["1万2000年前"]),
    ("1,200年前の話", ["1,200年前"]),
])
def test_amounts_are_kept_whole(text, expected):
    assert _auto_extract_terms(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("1858年の19世紀", ["1858年", "19世紀"]),
    ("5万円と1.5億円と500円", ["5万円", "1.5億円", "500円"]),
    ("8%から6.3%へ", ["8%", "6.3%"]),
    ("4,380kmと14か国", ["4,380km", "14か国"]),
    ("2024年に3,200万人", ["2024年", "3,200万人"]),
    ("最悪の展開へ...2026年秋", ["2026年"]),
    ("30万円〜40万円", ["30万円", "40万円"]),
])
def test_simple_numbers_are_unchanged(text, expected):
    assert _auto_extract_terms(text) == expected


def test_scene_edit_and_extra_candidates_use_the_whole_amount():
    terms = app._scene_fix_allowed_terms("一人暮らしの食料品は、月に4万4,659円かかっています。", "diagram")
    assert "4万4,659円" in terms
    assert "4,659円" not in terms
