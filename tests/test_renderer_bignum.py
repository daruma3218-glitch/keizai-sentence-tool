#!/usr/bin/env python3
"""巨大数字の表示崩れ対策（renderer）の pytest。

受け入れ基準:
- _fmt_num_jp: 大きな数を兆/億/万で短く正確に。端数は崩さずカンマにフォールバック
- _fit_fontsize: 幅に収まらない文字列はフォントを縮小、収まる文字列は基準サイズ
- 桁数が大きく違う comparison（例: 300円 vs 3億円）が崩れず 1920x1080 PNG になる
"""
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import renderer  # noqa: E402

THEME = {
    "bg": "#FFFDF7", "main": "#1E40AF", "accent": "#C2410C",
    "grid": "#E5E7EB", "text": "#1F2937", "font": "NotoSansJP",
}


# ---------- _fmt_num_jp ----------

def test_fmt_num_jp_basic():
    assert renderer._fmt_num_jp(300000000) == "3億"
    assert renderer._fmt_num_jp(300) == "300"
    assert renderer._fmt_num_jp(1200000) == "120万"
    assert renderer._fmt_num_jp(1000000000000) == "1兆"
    assert renderer._fmt_num_jp(305000000) == "3億500万"
    assert renderer._fmt_num_jp(123450000) == "1億2345万"


def test_fmt_num_jp_falls_back_for_remainder():
    # 万の倍数でない端数は崩さずカンマ表記（正確さ優先）
    assert renderer._fmt_num_jp(1234000) == "1,234,000"
    assert renderer._fmt_num_jp(6.3) == "6.3"


def test_fmt_val_jp_with_unit():
    assert renderer._fmt_val_jp(300000000, "円") == "3億円"
    assert renderer._fmt_val_jp(300, "円") == "300円"


# ---------- _fit_fontsize ----------

def test_fit_fontsize_shrinks_long_text():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=(renderer._W_IN, renderer._H_IN), dpi=renderer._DPI)
    try:
        base = 150.0
        long_size = renderer._fit_fontsize(fig, "0" * 40, 0.40, base, 20)
        short_size = renderer._fit_fontsize(fig, "3億円", 0.40, base, 20)
        assert long_size < base, "長い文字列はフォントを縮小すべき"
        assert long_size >= 20, "最小サイズは下回らない"
        assert short_size == base, "短い文字列は基準サイズのまま"
    finally:
        plt.close(fig)


# ---------- comparison（桁差が大きい）----------

def test_comparison_huge_number_renders(tmp_path):
    spec = {
        "chart_type": "comparison", "title": "宝くじの購入価格と1等賞金",
        "unit": "円", "highlight_index": 1,
        "series": [
            {"label": "購入価格（1枚）", "value": 300},
            {"label": "1等賞金", "value": 300000000},
        ],
    }
    out = tmp_path / "lottery.png"
    assert renderer.render_chart(spec, out, theme=THEME) is True
    with Image.open(out) as im:
        assert im.size == (1920, 1080)


def test_comparison_long_unit_three_values_does_not_overlap():
    """長い単位の3列比較でも、数値と単位の文字がスロット内に収まる。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    spec = {
        "chart_type": "comparison",
        "title": "天然ガス価格の比較",
        "unit": "ドル／1000立方メートル",
        "highlight_index": 0,
        "series": [
            {"label": "ロシア供給価格", "value": 129},
            {"label": "EU市場価格（下限）", "value": 350},
            {"label": "EU市場価格（上限）", "value": 430},
        ],
    }
    fig = plt.figure(figsize=(renderer._W_IN, renderer._H_IN), dpi=renderer._DPI)
    try:
        renderer._draw_comparison(fig, spec, THEME)
        fig.canvas.draw()
        rr = fig.canvas.get_renderer()
        # 数値行と単位行の各テキストが隣スロットへ食い込まないことを確認する。
        slot_w = fig.bbox.width / 3
        for text in fig.texts:
            y = text.get_position()[1]
            if 0.44 <= y <= 0.60 and text.get_text() != "vs":
                bb = text.get_window_extent(renderer=rr)
                assert bb.width <= slot_w * 0.82
    finally:
        plt.close(fig)


def _value_and_unit_texts(fig, unit):
    """図の中の「数」と「単位」の文字を (数, 単位) の組で返す（単位の文字列で探す）。"""
    units = [t for t in fig.texts if t.get_text() == unit]
    pairs = []
    for u in units:
        same_line = [t for t in fig.texts if t is not u and t.get_text() != "vs"
                     and abs(t.get_position()[1] - u.get_position()[1]) < 1e-9
                     and t.get_position()[0] < u.get_position()[0]]
        assert same_line, "単位と同じ行に数がない"
        num = max(same_line, key=lambda t: t.get_position()[0])
        pairs.append((num, u))
    return pairs


def test_big_number_unit_same_line_same_color_smaller():
    """2026-12-09 さゆみさん：数と単位は同じ行・同じ色、単位は小さく（下の行に別の色で書かない）。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    spec = {"chart_type": "big_number", "title": "値上げ率", "unit": "%", "value": 12.5,
            "series": [{"label": "コーヒー1杯", "value": 12.5}]}
    fig = plt.figure(figsize=(renderer._W_IN, renderer._H_IN), dpi=renderer._DPI)
    try:
        renderer._draw_big_number(fig, spec, THEME)
        fig.canvas.draw()
        rr = fig.canvas.get_renderer()
        [(num, unit)] = _value_and_unit_texts(fig, "%")
        assert num.get_text() == "12.5"
        assert num.get_color() == unit.get_color() == THEME["main"]
        assert unit.get_fontsize() < num.get_fontsize()
        assert num.get_verticalalignment() == unit.get_verticalalignment() == "baseline"
        bn, bu = num.get_window_extent(renderer=rr), unit.get_window_extent(renderer=rr)
        assert bn.x1 <= bu.x0 + 1, "単位は数の右に続ける"
        assert abs(bn.y0 - bu.y0) < bn.height * 0.35, "数と単位は同じ高さの行"
        assert bu.x1 <= fig.bbox.width * 0.96
    finally:
        plt.close(fig)


def test_comparison_value_unit_one_line_fits_slot():
    """長い単位でも、各列の「数＋単位」は1行・同じ色で列に収まる（隣に食い込まない）。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    unit = "ドル／1000立方メートル"
    spec = {"chart_type": "comparison", "title": "天然ガス価格の比較", "unit": unit,
            "highlight_index": 0,
            "series": [{"label": "ロシア供給価格", "value": 129},
                       {"label": "EU市場価格（下限）", "value": 350},
                       {"label": "EU市場価格（上限）", "value": 430}]}
    fig = plt.figure(figsize=(renderer._W_IN, renderer._H_IN), dpi=renderer._DPI)
    try:
        renderer._draw_comparison(fig, spec, THEME)
        fig.canvas.draw()
        rr = fig.canvas.get_renderer()
        slot_w = fig.bbox.width / 3
        pairs = sorted(_value_and_unit_texts(fig, unit), key=lambda p: p[0].get_position()[0])
        assert [p[0].get_text() for p in pairs] == ["129", "350", "430"]
        for i, (num, u) in enumerate(pairs):
            assert num.get_color() == u.get_color()
            assert u.get_fontsize() < num.get_fontsize()
            bn, bu = num.get_window_extent(renderer=rr), u.get_window_extent(renderer=rr)
            assert bu.x1 - bn.x0 <= slot_w * 0.82
            assert bn.x0 >= slot_w * i - 1 and bu.x1 <= slot_w * (i + 1) + 1
        assert pairs[0][0].get_color() == THEME["accent"]  # 強調する列は数も単位も同じ強調色
    finally:
        plt.close(fig)


def test_big_number_huge_renders(tmp_path):
    spec = {"chart_type": "big_number", "title": "1等賞金", "unit": "円", "value": 300000000}
    out = tmp_path / "big.png"
    assert renderer.render_chart(spec, out, theme=THEME) is True
    with Image.open(out) as im:
        assert im.size == (1920, 1080)


def test_deconflict_texts_separates_overlap():
    """重なる2つのラベルが、衝突回避で離れる（display bbox が重ならない）。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=(renderer._W_IN, renderer._H_IN), dpi=renderer._DPI)
    ax = fig.add_axes([0.05, 0.05, 0.9, 0.9])
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 10)
    try:
        t1 = ax.text(5, 5, "ベラルーシ", ha="center", va="center", fontsize=32, fontweight="bold")
        t2 = ax.text(5, 5, "キーウへの進軍ルート", ha="center", va="center", fontsize=24, fontweight="bold")
        renderer._deconflict_texts(fig, ax, [t1, t2])
        r = fig.canvas.get_renderer()
        b1 = t1.get_window_extent(renderer=r)
        b2 = t2.get_window_extent(renderer=r)
        # 上下左右どちらへ逃がしても、表示矩形が重ならなければよい。
        no_overlap = (
            b1.x0 >= b2.x1 - 1 or b2.x0 >= b1.x1 - 1 or
            b1.y0 >= b2.y1 - 1 or b2.y0 >= b1.y1 - 1
        )
        assert no_overlap, "重なったラベルが分離されていない"
    finally:
        plt.close(fig)


def test_clear_geo_cache_frees_memory():
    """地図キャッシュを読み込み→解放できる（512MB環境のOOM緩和）。空でも例外なし。"""
    # 空の状態で呼んでも落ちない
    renderer.clear_geo_cache()
    assert renderer._GEO_CACHE is None
    # 読み込み→解放→Noneを確認（geojson/shapely が無い環境でも _load_geo は {} を返す）
    renderer._load_geo()
    assert renderer._GEO_CACHE is not None  # ロード後はキャッシュが入る（{}含む）
    renderer.clear_geo_cache()
    assert renderer._GEO_CACHE is None  # 解放後は None（次回再読込）
