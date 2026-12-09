#!/usr/bin/env python3
"""renderer.py (v3 Step1) — chart を matplotlib で決定論レンダリング（LLM不使用）

2026-06-12 安福: AI 製グラフの「数値ズレ・日本語文字化け」を構造的に排除するため新設。
原稿に書かれた数値をそのまま描画し、日本語は同梱フォントで描く。
verifier による検品（確率的）を不要にする。

入力: chart_spec（dict, §3.2）/ chart_theme（dict, channels.json）
出力: 1920x1080(16:9) PNG。成功で True、失敗で False（呼び出し側で engine:ai へ降格）。
LLM は一切使わない。
"""

import math
import re
import sys
import os
import threading
from pathlib import Path

import matplotlib
matplotlib.use("Agg")  # ヘッドレス（サーバ）
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm

# matplotlib(pyplot) はスレッドセーフではない。パイプラインスレッドの描画と
# Flask リクエストスレッドの個別再生成（render_chart/render_map）が同時に走ると
# グローバル状態が壊れ得るため、描画全体をこのロックで直列化する。
_RENDER_LOCK = threading.Lock()

# ===== フォント登録（文字化けを構造的に排除）=====
_ASSETS = Path(__file__).parent / "assets"
_FONT_DIR = _ASSETS / "fonts"
_FONT_NAME = "Noto Sans JP"


def _register_fonts() -> bool:
    ok = False
    for fname in ("NotoSansJP-Regular.ttf", "NotoSansJP-Bold.ttf"):
        p = _FONT_DIR / fname
        if p.exists():
            try:
                fm.fontManager.addfont(str(p))
                ok = True
            except Exception:
                pass
    if ok:
        matplotlib.rcParams["font.family"] = _FONT_NAME
    matplotlib.rcParams["axes.unicode_minus"] = False  # マイナス記号の豆腐対策
    return ok


FONTS_AVAILABLE = _register_fonts()

# ===== 既定テーマ（channels.json の chart_theme で上書き）=====
DEFAULT_THEME = {
    "bg": "#FFFDF7", "main": "#1E40AF", "accent": "#C2410C",
    "grid": "#E5E7EB", "text": "#1F2937", "font": "NotoSansJP",
}

# 出力サイズ: 19.2 x 10.8 inch * 100dpi = 1920x1080
_W_IN, _H_IN, _DPI = 19.2, 10.8, 100

VALID_CHART_TYPES = ("bar", "line", "pie", "big_number", "comparison", "timeline")

# 描画レイヤー。図形・線・棒は低く、文字と文字背景は必ず前面に置く。
Z_GRID = 0
Z_SHAPE = 2
Z_LINE = 3
Z_TEXT = 20
Z_TITLE = 30


# ===== 数値フォーマット =====
def _fmt_num(v) -> str:
    """数値を見やすく整形（整数はカンマ区切り、小数は無駄な0を落とす）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f == int(f):
        return f"{int(f):,}"
    s = f"{f:,.2f}".rstrip("0").rstrip(".")
    return s


def _fmt_val(v, unit: str = "") -> str:
    s = _fmt_num(v)
    return f"{s}{unit}" if unit else s


def _fmt_num_jp(v) -> str:
    """大きな数を 兆/億/万 で読みやすく短く整形（巨大数字の表示崩れ・桁見間違い防止）。

    例: 300000000 → "3億" / 1200000 → "120万" / 1000000000000 → "1兆".
    端数があり崩れる場合（10^4 の倍数でない等）はカンマ区切りにフォールバックして
    正確さを保つ。小数もそのまま（_fmt_num）。
    """
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f != int(f):
        return _fmt_num(v)
    n = int(f)
    neg = n < 0
    n = abs(n)
    # 10^4 未満、または 10^4 の倍数でない（万未満の端数がある）→ カンマ表記で正確に
    if n < 10000 or n % 10000 != 0:
        return _fmt_num(v)
    cho = n // 10**12
    oku = (n % 10**12) // 10**8
    man = (n % 10**8) // 10**4
    parts = []
    if cho:
        parts.append(f"{cho:,}兆")  # 兆は桁が大きくなり得るのでカンマ可
    if oku:
        parts.append(f"{oku}億")    # 億・万は 0〜9999 なのでカンマ不要
    if man:
        parts.append(f"{man}万")
    if not parts:
        return _fmt_num(v)
    s = "".join(parts)
    return f"-{s}" if neg else s


def _fmt_val_jp(v, unit: str = "") -> str:
    s = _fmt_num_jp(v)
    return f"{s}{unit}" if unit else s


def _fit_fontsize(fig, s: str, max_w_frac: float, base_size: float,
                  min_size: float, weight: str = "bold") -> float:
    """文字列 s が図幅の max_w_frac 以内に収まる最大フォントサイズを返す（実寸計測）。

    巨大数字（例: 300,000,000円）が固定サイズで隣や中央に食い込む崩れを防ぐ。
    計測に失敗しても落ちないよう、文字数からの概算にフォールバックする。
    """
    if not s:
        return base_size
    fig_w_px = fig.get_size_inches()[0] * fig.dpi
    target = max_w_frac * fig_w_px
    w = None
    try:
        renderer = fig.canvas.get_renderer()
        t = fig.text(0.5, 0.5, s, fontsize=base_size, fontweight=weight)
        try:
            w = t.get_window_extent(renderer=renderer).width
        finally:
            t.remove()
    except Exception:
        w = None
    if not w or w <= 0:
        # フォールバック: 全角想定で広めに概算（収めきれず崩れるより安全側）
        w = len(s) * base_size * 0.7
    if w <= target:
        return base_size
    return max(min_size, base_size * target / w)


# 数と単位の大きさの比（2026-12-09 さゆみさん「数と単位の色が違う・改行されてるのがすごい気になる」
# 「単位がちっちゃくなってるのめっちゃいい」）。数と単位は同じ行・同じ色で、単位だけ小さく書く。
UNIT_SIZE_RATIO = 0.5


def _text_width_px(fig, s: str, size: float, weight: str = "bold") -> float:
    """文字列の実寸の幅（ピクセル）。計測できない時は文字数から広めに概算する。"""
    if not s:
        return 0.0
    try:
        renderer = fig.canvas.get_renderer()
        t = fig.text(0.5, 0.5, s, fontsize=size, fontweight=weight)
        try:
            w = t.get_window_extent(renderer=renderer).width
        finally:
            t.remove()
        if w and w > 0:
            return float(w)
    except Exception:
        pass
    return len(s) * size * 0.7 * fig.dpi / 72


def _value_unit_size(fig, num_str: str, unit: str, max_w_frac: float,
                     base_size: float, min_size: float) -> float:
    """「数＋小さな単位」を1行で max_w_frac に収める、数の文字の大きさ。"""
    fig_w_px = fig.get_size_inches()[0] * fig.dpi
    target = max_w_frac * fig_w_px
    total = (_text_width_px(fig, num_str, base_size)
             + _text_width_px(fig, str(unit or ""), base_size * UNIT_SIZE_RATIO))
    if total <= 0 or total <= target:
        return base_size
    return max(min_size, base_size * target / total)


def _draw_value_with_unit(fig, cx: float, cy: float, num_str: str, unit: str,
                          size: float, color: str):
    """数と単位を同じ行・同じ色で、横の中心 cx・縦の中心 cy に書く（単位は小さく、下の線をそろえる）。"""
    unit = str(unit or "")
    usize = size * UNIT_SIZE_RATIO
    fig_w_px = fig.get_size_inches()[0] * fig.dpi
    fig_h_px = fig.get_size_inches()[1] * fig.dpi
    wn = _text_width_px(fig, num_str, size)
    wu = _text_width_px(fig, unit, usize) if unit else 0.0
    gap = size * 0.04 * fig.dpi / 72 if unit else 0.0
    left = cx - (wn + gap + wu) / 2 / fig_w_px
    # 数字の高さ（約0.72em）の真ん中を cy に置く。単位も同じ下の線に乗せる。
    baseline = cy - (0.36 * size * fig.dpi / 72) / fig_h_px
    fig.text(left, baseline, num_str, ha="left", va="baseline",
             fontsize=size, fontweight="bold", color=color, zorder=Z_TEXT)
    if unit:
        fig.text(left + (wn + gap) / fig_w_px, baseline, unit, ha="left", va="baseline",
                 fontsize=usize, fontweight="bold", color=color, zorder=Z_TEXT)


def _series(spec: dict):
    """series を [(label, value)] に正規化。value は数値化できるものだけ。"""
    out = []
    for it in (spec.get("series") or []):
        if not isinstance(it, dict):
            continue
        out.append((str(it.get("label", "")), it.get("value")))
    return out


def _num_series(spec: dict):
    """数値 series のみ [(label, float)]。数値化できない要素は除外。"""
    out = []
    for label, val in _series(spec):
        try:
            out.append((label, float(val)))
        except (TypeError, ValueError):
            continue
    return out


# ===== 共通の装飾（タイトル・出典）=====
def _draw_title_and_source(fig, spec: dict, theme: dict):
    title = (spec.get("title") or "").strip()
    if title:
        fig.text(0.5, 0.93, title, ha="center", va="top",
                 fontsize=46, fontweight="bold", color=theme["text"],
                 zorder=Z_TITLE)
    src = (spec.get("source_note") or "").strip()
    if src:
        fig.text(0.98, 0.03, f"出典: {src}", ha="right", va="bottom",
                 fontsize=20, color="#6B7280", zorder=Z_TITLE)


def _palette(theme: dict, n: int):
    """main/accent を基点に n 色のパレットを作る（虹色は使わない）。"""
    base = [theme["main"], theme["accent"], "#0F766E", "#7C3AED", "#B45309", "#475569"]
    if n <= len(base):
        return base[:n]
    # 足りなければ薄い繰り返し
    return [base[i % len(base)] for i in range(n)]


# ===== 各 chart_type の描画 =====
def _draw_bar(fig, spec: dict, theme: dict):
    data = _num_series(spec)
    if not data:
        raise ValueError("bar: 数値 series が空")
    labels = [d[0] for d in data]
    values = [d[1] for d in data]
    unit = spec.get("unit", "")
    hi = spec.get("highlight_index")
    ax = fig.add_axes([0.10, 0.13, 0.84, 0.68])
    ax.set_facecolor(theme["bg"])
    colors = [theme["main"]] * len(values)
    if isinstance(hi, int) and 0 <= hi < len(values):
        colors[hi] = theme["accent"]
    bars = ax.bar(range(len(values)), values, color=colors, width=0.62, zorder=Z_SHAPE)
    ax.set_xticks(range(len(values)))
    ax.set_xticklabels(labels, fontsize=28, color=theme["text"])
    ax.tick_params(axis="y", labelsize=22, colors="#6B7280")
    ax.grid(axis="y", color=theme["grid"], linewidth=1, zorder=Z_GRID)
    for sp in ("top", "right", "left"):
        ax.spines[sp].set_visible(False)
    ax.spines["bottom"].set_color(theme["grid"])
    # 値ラベル（軸を読ませない）
    top = max(values) if values else 1
    for i, b in enumerate(bars):
        ax.text(b.get_x() + b.get_width() / 2, b.get_height() + top * 0.02,
                _fmt_val(values[i], unit), ha="center", va="bottom",
                fontsize=28, fontweight="bold", color=theme["text"],
                zorder=Z_TEXT,
                bbox=dict(boxstyle="round,pad=0.10", facecolor=theme["bg"],
                          edgecolor="none", alpha=0.82))
    ax.set_ylim(0, top * 1.18)


_YEAR_LABEL_RE = re.compile(r"^\s*(\d{4})\s*(?:年)?\s*(?:(\d{1,2})\s*月)?\s*$")


def _time_positions(labels):
    """ラベルがすべて年（「1984」「2025年7月」）なら実際の時間の位置を返す。違えば None（等間隔）。

    素材レポートと同じく、期間が違うのに等間隔に並べない（2026-09-27 実データのグラフ）。
    """
    out = []
    for label in labels:
        m = _YEAR_LABEL_RE.match(str(label))
        if not m:
            return None
        year, month = int(m.group(1)), int(m.group(2) or 1)
        out.append(year + (month - 1) / 12)
    return out if len(set(out)) == len(out) else None


def _draw_line(fig, spec: dict, theme: dict):
    data = _num_series(spec)
    if not data:
        raise ValueError("line: 数値 series が空")
    labels = [d[0] for d in data]
    values = [d[1] for d in data]
    unit = spec.get("unit", "")
    ax = fig.add_axes([0.10, 0.13, 0.84, 0.68])
    ax.set_facecolor(theme["bg"])
    xs = _time_positions(labels) or list(range(len(values)))
    ax.plot(xs, values, color=theme["main"], linewidth=4,
            marker="o", markersize=12, markerfacecolor=theme["accent"],
            markeredgecolor="white", markeredgewidth=2, zorder=Z_LINE)
    # 軸の目盛り: 点が多いときは間引く（最初と最後は必ず出す）
    step = max(1, math.ceil(len(xs) / 8))
    tick_idx = sorted(set(list(range(0, len(xs), step)) + [len(xs) - 1]))
    # 時間の間隔が近い目盛りは文字が重なるので、最後の時点を残して手前を落とす（例: 2022 と 2025年7月）。
    # 文字幅（26pt: 数字 約18px・漢字 約30px・余白40px）と軸の長さ（約1610px）から必要な間隔を見積もる
    span = (max(xs) - min(xs)) or 1
    px_per_unit = 1610 / (span * 1.1)

    def _label_px(text):
        return sum(18 if ch.isascii() else 30 for ch in str(text))

    kept = []
    for i in tick_idx:
        need = ((_label_px(labels[kept[-1]]) + _label_px(labels[i])) / 2 + 40) / px_per_unit if kept else 0
        if kept and xs[i] - xs[kept[-1]] < need:
            if i == len(xs) - 1:
                kept[-1] = i
            continue
        kept.append(i)
    tick_idx = kept
    ax.set_xticks([xs[i] for i in tick_idx])
    ax.set_xticklabels([labels[i] for i in tick_idx], fontsize=26, color=theme["text"])
    ax.tick_params(axis="y", labelsize=22, colors="#6B7280")
    ax.grid(axis="y", color=theme["grid"], linewidth=1, zorder=Z_GRID)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    for sp in ("bottom", "left"):
        ax.spines[sp].set_color(theme["grid"])
    rng = (max(values) - min(values)) or max(abs(max(values)), 1)
    # 値の吹き出し: 8点以下は全部、多いときは最初・最後・最大・最小だけ（読める数に絞る）
    if len(values) <= 8:
        label_idx = range(len(values))
    else:
        label_idx = sorted({0, len(values) - 1, values.index(max(values)), values.index(min(values))})
    for i in label_idx:
        ax.text(xs[i], values[i] + rng * 0.04, _fmt_val(values[i], unit), ha="center", va="bottom",
                fontsize=24, fontweight="bold", color=theme["text"],
                zorder=Z_TEXT,
                bbox=dict(boxstyle="round,pad=0.10", facecolor=theme["bg"],
                          edgecolor="none", alpha=0.82))
    if spec.get("show_change") and len(values) >= 2 and values[0]:
        # 始点の値の点線と、終点の増減（▲▼%）。下がったら赤・上がったら青（素材レポートと同じ）
        ax.axhline(values[0], color="#9CA3AF", linewidth=2, linestyle=(0, (6, 5)), zorder=Z_GRID)
        change = (values[-1] - values[0]) / abs(values[0]) * 100
        mark, color = ("▼", "#DC2626") if change < 0 else ("▲", "#1D4ED8")
        ax.text(xs[-1], values[-1] - rng * 0.06, f"{mark}{abs(change):.0f}%", ha="center", va="top",
                fontsize=30, fontweight="bold", color=color, zorder=Z_TEXT)
    pad = (max(xs) - min(xs)) * 0.05 or 0.5
    ax.set_xlim(min(xs) - pad, max(xs) + pad)
    ax.set_ylim(min(values) - rng * 0.22, max(values) + rng * 0.20)


def _draw_pie(fig, spec: dict, theme: dict):
    data = _num_series(spec)
    if not data:
        raise ValueError("pie: 数値 series が空")
    labels = [d[0] for d in data]
    values = [abs(d[1]) for d in data]
    hi = spec.get("highlight_index")
    explode = [0.06 if (isinstance(hi, int) and i == hi) else 0 for i in range(len(values))]
    ax = fig.add_axes([0.18, 0.10, 0.64, 0.70])
    colors = _palette(theme, len(values))
    wedges, _txts, autotxts = ax.pie(
        values, labels=labels, explode=explode, colors=colors,
        autopct=lambda p: f"{p:.0f}%", startangle=90, counterclock=False,
        textprops={"fontsize": 28, "color": theme["text"], "zorder": Z_TEXT},
        wedgeprops={"edgecolor": theme["bg"], "linewidth": 3},
    )
    for at in autotxts:
        at.set_color("white")
        at.set_fontsize(26)
        at.set_fontweight("bold")
        at.set_zorder(Z_TEXT)
    ax.set_aspect("equal")


def _draw_big_number(fig, spec: dict, theme: dict):
    """巨大数字 + 単位 + ラベル（テロップ的な説明画面）。"""
    data = _series(spec)
    # 数値を1つ取り出す（series[0] または spec['value']）
    val = None
    label = ""
    if data:
        label, val = data[0]
    if val is None:
        val = spec.get("value")
    if val is None:
        raise ValueError("big_number: 値がない")
    unit = spec.get("unit", "")
    # 巨大数字は 億/万 表記＋実寸で図幅90%に収める（桁あふれ・見間違い防止）。
    # 単位は数と同じ行・同じ色で小さく添える（2026-12-09 さゆみさん。以前は下の行に別の色で書いていた）。
    num_str = _fmt_num_jp(val)
    nsize = _value_unit_size(fig, num_str, unit, 0.90, 260, 70)
    _draw_value_with_unit(fig, 0.5, 0.48, num_str, unit, nsize, theme["main"])
    if label:
        lsize = _fit_fontsize(fig, label, 0.9, 46, 24, weight="normal")
        fig.text(0.5, 0.20, label, ha="center", va="center",
                 fontsize=lsize, color=theme["text"], zorder=Z_TEXT)


def _draw_comparison(fig, spec: dict, theme: dict):
    """2値（以上）を巨大数字で横並び比較（A vs B）。

    各値は 億/万 表記にし、自分のスロット幅に収まるようフォントを自動縮小する。
    桁数の違う数字（例: 300円 と 3億円）が中央や隣に食い込む崩れを構造的に防ぐ。
    """
    data = _series(spec)
    if len(data) < 2:
        raise ValueError("comparison: 2つ以上の値が必要")
    data = data[:3]  # 最大3
    unit = str(spec.get("unit", "") or "")
    hi = spec.get("highlight_index")
    n = len(data)
    slot = 1.0 / n
    # 数と単位は同じ行・同じ色で、単位だけ小さく書く（2026-12-09 さゆみさん）。
    # 以前は単位が長い（例: ドル/1000立方メートル）か3列の時に、単位を下の行へ別の色で分けていた。
    # 今は「数＋小さな単位」の幅を列の78%に収まるまで小さくして、隣の値と重ならないようにする。
    val_texts = [_fmt_num_jp(val) for (_, val) in data]
    vsize = min(_value_unit_size(fig, t, unit, slot * 0.78, 150, 30) for t in val_texts)
    # ラベルもスロット90%に収める
    lsize = min(_fit_fontsize(fig, lab, slot * 0.9, 44, 22, weight="normal")
                for (lab, _) in data)
    for i, (label, val) in enumerate(data):
        cx = slot * (i + 0.5)
        color = theme["accent"] if (isinstance(hi, int) and i == hi) else theme["main"]
        _draw_value_with_unit(fig, cx, 0.54, val_texts[i], unit, vsize, color)
        fig.text(cx, 0.30, label, ha="center", va="center",
                 fontsize=lsize, color=theme["text"], zorder=Z_TEXT)
    # スロット境界に "vs"（数値とは別レイヤ・小さめ。値が78%なので境界に隙間が残る）
    for i in range(n - 1):
        fig.text(slot * (i + 1), 0.54, "vs",
                 ha="center", va="center", fontsize=36,
                 color="#9CA3AF", zorder=Z_TEXT)


def _draw_timeline(fig, spec: dict, theme: dict):
    """横一直線のタイムライン。series=[{label: 時点, value: 出来事(文字 or 数値)}]。"""
    data = _series(spec)
    if not data:
        raise ValueError("timeline: series が空")
    data = data[:6]
    ax = fig.add_axes([0.06, 0.18, 0.88, 0.58])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.plot([0.04, 0.96], [0.5, 0.5], color=theme["grid"], linewidth=4, zorder=Z_GRID)
    n = len(data)
    xs = [0.08 + (0.84) * (i / max(1, n - 1)) for i in range(n)]
    for i, (label, val) in enumerate(data):
        x = xs[i]
        ax.scatter([x], [0.5], s=420, color=theme["accent"], zorder=Z_SHAPE,
                   edgecolors="white", linewidths=3)
        up = (i % 2 == 0)
        ty = 0.72 if up else 0.28
        ax.text(x, 0.5 + (0.10 if up else -0.10), str(label), ha="center",
                va=("bottom" if up else "top"), fontsize=30,
                fontweight="bold", color=theme["main"], zorder=Z_TEXT)
        ax.text(x, ty, str(val), ha="center", va=("bottom" if up else "top"),
                fontsize=26, color=theme["text"], wrap=True, zorder=Z_TEXT)


_DRAWERS = {
    "bar": _draw_bar, "line": _draw_line, "pie": _draw_pie,
    "big_number": _draw_big_number, "comparison": _draw_comparison,
    "timeline": _draw_timeline,
}


def render_chart(spec: dict, output_path, theme: dict = None) -> bool:
    """chart_spec を 1920x1080 PNG に描画する（スレッド間で直列化）。

    成功で True。spec 不正・描画失敗時は False を返し、図は作らない
    （呼び出し側で engine:ai の従来ルートへ降格すること）。
    """
    with _RENDER_LOCK:
        return _in_fresh_thread(_render_chart_locked, spec, output_path, theme)


def _stack_depth() -> int:
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    return depth


def _in_fresh_thread(fn, *args):
    """描画を新しいスレッドで行い、結果を返す（呼び出し元の積み上がった呼び出しの深さを持ち込まない）。

    2026-09-27 本番で、同じグラフが手元では描けるのに「maximum recursion depth exceeded」で
    落ちた（実データのグラフの折れ線・利益の棒）。呼び出し元（生成の流れ）の深さに左右されない
    よう、描画は毎回まっさらなスレッドで行う。_RENDER_LOCK は呼び出し側が持ったまま待つ。
    """
    box = {}

    def run():
        box["result"] = fn(*args)

    worker = threading.Thread(target=run, name="renderer", daemon=True)
    worker.start()
    worker.join()
    return box.get("result", False)


def _render_chart_locked(spec: dict, output_path, theme: dict = None) -> bool:
    if not isinstance(spec, dict):
        return False
    theme = {**DEFAULT_THEME, **(theme or {})}
    ctype = spec.get("chart_type", "bar")
    drawer = _DRAWERS.get(ctype, _draw_bar)
    fig = None
    try:
        fig = plt.figure(figsize=(_W_IN, _H_IN), dpi=_DPI)
        fig.patch.set_facecolor(theme["bg"])
        drawer(fig, spec, theme)
        _draw_title_and_source(fig, spec, theme)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(str(output_path), dpi=_DPI, facecolor=theme["bg"])
        return True
    except Exception as e:
        print(f"  [renderer ERROR] chart_type={ctype}: {str(e)[:140]}", flush=True)
        if isinstance(e, RecursionError):
            # どこで深くなったかを残す（本番だけで起きるため）
            import traceback
            names = [f.name for f in traceback.extract_tb(e.__traceback__)]
            print(f"  [renderer ERROR] depth={_stack_depth()} limit={sys.getrecursionlimit()} "
                  f"frames={len(names)} first={names[:6]} last={names[-8:]}", flush=True)
        return False
    finally:
        if fig is not None:
            plt.close(fig)
        else:
            plt.close("all")


# ============================================================
# Map (v3 Step2) — Natural Earth 1:50m + matplotlib（LLM不使用）
# 2026-06-12 安福: AI製「航空写真風」地図の国境デタラメ事故を防ぐため、
# 正確な GeoJSON を同梱して決定論描画する。海色・国塗り分け・ラベル・矢印。
# ============================================================
_GEO_PATH = _ASSETS / "geo" / "ne_50m_admin_0_countries.geojson"
_GEO_CACHE = None  # {iso3: {"name_ja": str, "geom": shapely, "rings": [[(lon,lat)...]]}}

VALID_MAP_TYPES = ("highlight", "route", "neighbors")

# extent プリセット（lon0, lon1, lat0, lat1）。地政学チャンネルで頻出の範囲を固定。
_EXTENTS = {
    "world": (-168.0, 190.0, -58.0, 84.0),
    "europe": (-26.0, 50.0, 33.0, 72.0),
    "asia": (40.0, 150.0, 3.0, 58.0),
    "former_ussr": (18.0, 180.0, 35.0, 82.0),
}


def _geom_to_rings(geom: dict):
    """GeoJSON geometry → 外環座標 [[(lon,lat),...], ...]（穴は無視）。"""
    t = geom.get("type")
    c = geom.get("coordinates")
    rings = []
    try:
        if t == "Polygon" and c:
            rings.append([(float(x), float(y)) for x, y in c[0]])
        elif t == "MultiPolygon" and c:
            for poly in c:
                if poly:
                    rings.append([(float(x), float(y)) for x, y in poly[0]])
    except Exception:
        return []
    return rings


def _load_geo():
    """同梱 GeoJSON を読み込み iso3 で索引化（初回のみ。shapely で重心算出用）。"""
    global _GEO_CACHE
    if _GEO_CACHE is not None:
        return _GEO_CACHE
    cache = {}
    try:
        import json as _json
        from shapely.geometry import shape
        data = _json.loads(_GEO_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  [renderer map] GeoJSON 読込失敗: {str(e)[:100]}", flush=True)
        _GEO_CACHE = {}
        return _GEO_CACHE
    for f in data.get("features", []):
        p = f.get("properties", {}) or {}
        iso = p.get("ISO_A3")
        if not iso or iso == "-99":
            iso = p.get("ADM0_A3") or p.get("ISO_A3_EH")
        if not iso or iso == "-99":
            continue
        geom = f.get("geometry")
        if not geom:
            continue
        rings = _geom_to_rings(geom)
        if not rings:
            continue
        try:
            sgeom = shape(geom)
        except Exception:
            sgeom = None
        cache[iso] = {"name_ja": p.get("NAME_JA") or p.get("NAME") or iso,
                      "geom": sgeom, "rings": rings}
    _GEO_CACHE = cache
    return cache


def clear_geo_cache():
    """地図描画後に GeoJSON（shapely 幾何）の常駐キャッシュを解放する。

    Natural Earth の全世界ポリゴンを shapely 幾何として保持するため数十MB規模。
    画像生成フェーズ（最もメモリを使う）の前に解放して 512MB 環境の OOM を緩和する。
    次に地図描画が必要になれば _load_geo が再読込する（決定論なので結果は不変）。
    """
    global _GEO_CACHE
    _GEO_CACHE = None
    try:
        import gc
        gc.collect()
    except Exception:
        pass


def _rep_point(info, extent=None):
    """ラベル/矢印用の代表点（内点）。extent を渡すと、表示範囲に交差した
    可視部分の中で代表点を取る（ロシア等の大国でも画面内に配置される）。"""
    g = info.get("geom")
    try:
        if g is None:
            raise ValueError
        if extent is not None:
            from shapely.geometry import box
            x0, x1, y0, y1 = extent
            clipped = g.intersection(box(x0, y0, x1, y1))
            if (not clipped.is_empty) and clipped.area > 0:
                g = clipped
        if g.geom_type == "MultiPolygon":
            g = max(g.geoms, key=lambda x: x.area)
        pt = g.representative_point()
        return (pt.x, pt.y)
    except Exception:
        ring = max(info["rings"], key=len)
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        return (sum(xs) / len(xs), sum(ys) / len(ys))


def _lighten(hex_color: str, amt: float = 0.55) -> str:
    try:
        h = hex_color.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        r = int(r + (255 - r) * amt)
        g = int(g + (255 - g) * amt)
        b = int(b + (255 - b) * amt)
        return f"#{r:02X}{g:02X}{b:02X}"
    except Exception:
        return hex_color


def _country_bbox(info):
    """1国の外接矩形 (x0, x1, y0, y1)。リングが無ければ None。"""
    xs0, xs1, ys0, ys1 = 180, -180, 90, -90
    for ring in info.get("rings") or []:
        for x, y in ring:
            xs0, xs1 = min(xs0, x), max(xs1, x)
            ys0, ys1 = min(ys0, y), max(ys1, y)
    if xs0 > xs1:
        return None
    return (xs0, xs1, ys0, ys1)


def _auto_extent(geo: dict, countries: list):
    """対象国群にフィットする表示範囲を計算する（余白・最小スパンつき）。

    ロシアのように日付変更線をまたぐ超巨大国は、全リングを含めると
    (-180..180) の無意味な範囲になるため、他の対象国の近傍にある部分だけを
    取り込む（例: RUS+BLR+DEU → 西ロシア〜欧州の回廊にフィット）。
    """
    boxes = []
    giants = []
    for iso in countries:
        info = geo.get(iso)
        if not info:
            continue
        b = _country_bbox(info)
        if b is None:
            continue
        if (b[1] - b[0]) > 180:  # 日付変更線またぎ（ロシア等）
            giants.append(info)
        else:
            boxes.append(b)
    if not boxes and not giants:
        return None
    if boxes:
        xs0 = min(b[0] for b in boxes); xs1 = max(b[1] for b in boxes)
        ys0 = min(b[2] for b in boxes); ys1 = max(b[3] for b in boxes)
        # 巨大国は「他の対象国の近傍」にある頂点だけ取り込む
        for info in giants:
            wx0, wx1 = xs0 - 35.0, xs1 + 35.0
            wy0, wy1 = ys0 - 25.0, ys1 + 25.0
            found = False
            for ring in info.get("rings") or []:
                for x, y in ring:
                    if wx0 <= x <= wx1 and wy0 <= y <= wy1:
                        xs0, xs1 = min(xs0, x), max(xs1, x)
                        ys0, ys1 = min(ys0, y), max(ys1, y)
                        found = True
            if not found:
                p = _rep_point(info)
                xs0, xs1 = min(xs0, p[0] - 15), max(xs1, p[0] + 15)
                ys0, ys1 = min(ys0, p[1] - 8), max(ys1, p[1] + 8)
    else:
        # 巨大国のみ（例: ロシア単体）→ 自動ズームは不適。呼び出し側でプリセットに任せる
        return None
    padx = max(4.0, (xs1 - xs0) * 0.25)
    pady = max(4.0, (ys1 - ys0) * 0.25)
    x0, x1 = xs0 - padx, xs1 + padx
    y0, y1 = ys0 - pady, ys1 + pady
    # 寄りすぎ防止（最小スパン）と世界範囲へのクランプ
    if (x1 - x0) < 24:
        cx = (x0 + x1) / 2
        x0, x1 = cx - 12, cx + 12
    if (y1 - y0) < 14:
        cy = (y0 + y1) / 2
        y0, y1 = cy - 7, cy + 7
    return (max(-180.0, x0), min(190.0, x1), max(-60.0, y0), min(84.0, y1))


def _resolve_extent(spec: dict, geo: dict, countries: list):
    ext = (spec.get("extent") or "").strip()
    preset = _EXTENTS.get(ext)
    auto = _auto_extent(geo, countries)
    if preset is not None:
        # プリセット指定でも、対象国が十分小さい（プリセット面積の35%未満）なら
        # 自動ズームを優先する。「世界地図の隅に対象国が小さく」を防ぐ。
        # 対象が1国だけの場合はプリセット尊重（大国のクロップ事故を避ける）。
        if auto is not None and len(countries) >= 2:
            pa = (preset[1] - preset[0]) * (preset[3] - preset[2])
            aa = (auto[1] - auto[0]) * (auto[3] - auto[2])
            if aa < pa * 0.35:
                return auto
        return preset
    # custom / 未知 → 自動フィット（従来挙動）
    if auto is None:
        return _EXTENTS["world"]
    return auto


def _shift_text_px(ax, t, dx, dy):
    """テキストを表示ピクセル単位で移動（位置は data 座標で保持）。"""
    x, y = t.get_position()
    disp = ax.transData.transform((x, y))
    nd = ax.transData.inverted().transform((disp[0] + dx, disp[1] + dy))
    t.set_position((nd[0], nd[1]))


def _clamp_text_to_axes(fig, ax, t, renderer, pad_px=18):
    """テキスト全体が地図の描画枠から大きくはみ出さないよう戻す。"""
    try:
        bb = t.get_window_extent(renderer=renderer)
        ab = ax.get_window_extent(renderer=renderer)
    except Exception:
        return
    dx = dy = 0
    if bb.x0 < ab.x0 + pad_px:
        dx = ab.x0 + pad_px - bb.x0
    elif bb.x1 > ab.x1 - pad_px:
        dx = ab.x1 - pad_px - bb.x1
    if bb.y0 < ab.y0 + pad_px:
        dy = ab.y0 + pad_px - bb.y0
    elif bb.y1 > ab.y1 - pad_px:
        dy = ab.y1 - pad_px - bb.y1
    if dx or dy:
        _shift_text_px(ax, t, dx, dy)


def _route_label_position(ax, x1, y1, x2, y2, offset_px=52, side=1):
    """ルート線ラベルを線の真上ではなく、線に直交する方向へ少し逃がす。"""
    mid = ax.transData.transform(((x1 + x2) / 2, (y1 + y2) / 2))
    p1 = ax.transData.transform((x1, y1))
    p2 = ax.transData.transform((x2, y2))
    vx, vy = p2[0] - p1[0], p2[1] - p1[1]
    length = math.hypot(vx, vy) or 1.0
    nx, ny = -vy / length * side, vx / length * side
    if ny < 0:
        nx, ny = -nx, -ny
    pos = ax.transData.inverted().transform((mid[0] + nx * offset_px, mid[1] + ny * offset_px))
    return pos[0], pos[1]


def _deconflict_texts(fig, ax, texts, pad_px=24, max_iter=80):
    """重なるラベルを上下左右にずらして衝突を解消（display座標で判定）。

    地図の国名ラベルとルート区間ラベルが密集地（例: ウクライナ/ベラルーシ周辺）で
    重なって読めなくなる問題を防ぐ。縦方向だけでは左端・国境付近の密集に弱いため、
    重なり量が小さい軸へ逃がし、各反復で地図枠内へ戻す。
    """
    texts = [t for t in texts if t is not None]
    if len(texts) < 2:
        return
    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
    except Exception:
        return
    for _ in range(max_iter):
        try:
            boxes = [t.get_window_extent(renderer=renderer) for t in texts]
        except Exception:
            return
        moved = False
        for i in range(len(texts)):
            for j in range(i + 1, len(texts)):
                bi, bj = boxes[i], boxes[j]
                # 矩形が重なっているか（パディング込み）
                if (bi.x0 < bj.x1 + pad_px and bj.x0 < bi.x1 + pad_px and
                        bi.y0 < bj.y1 + pad_px and bj.y0 < bi.y1 + pad_px):
                    overlap_x = min(bi.x1, bj.x1) - max(bi.x0, bj.x0) + pad_px
                    overlap_y = min(bi.y1, bj.y1) - max(bi.y0, bj.y0) + pad_px
                    if overlap_x <= 0 or overlap_y <= 0:
                        continue
                    cix, ciy = (bi.x0 + bi.x1) / 2, (bi.y0 + bi.y1) / 2
                    cjx, cjy = (bj.x0 + bj.x1) / 2, (bj.y0 + bj.y1) / 2
                    # 重なりが小さい軸に逃がす方が見た目の移動量が少ない。
                    if overlap_x < overlap_y * 1.4:
                        shift = overlap_x / 2 + 2
                        direction = 1 if (cix >= cjx or (abs(cix - cjx) < 0.1 and i % 2 == 0)) else -1
                        _shift_text_px(ax, texts[i], direction * shift, 0)
                        _shift_text_px(ax, texts[j], -direction * shift, 0)
                    else:
                        shift = overlap_y / 2 + 2
                        direction = 1 if (ciy >= cjy or (abs(ciy - cjy) < 0.1 and i % 2 == 0)) else -1
                        _shift_text_px(ax, texts[i], 0, direction * shift)
                        _shift_text_px(ax, texts[j], 0, -direction * shift)
                    moved = True
        for t in texts:
            _clamp_text_to_axes(fig, ax, t, renderer, pad_px=18)
        if not moved:
            break
        try:
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
        except Exception:
            return


def render_map(spec: dict, output_path, theme: dict = None) -> bool:
    """map_spec を 1920x1080 PNG に描画する（スレッド間で直列化）。

    成功で True。解決できる国が無い/描画失敗時は False（呼び出し側で
    route を illustration(engine:ai) へ降格すること）。
    """
    with _RENDER_LOCK:
        return _in_fresh_thread(_render_map_locked, spec, output_path, theme)


def _render_map_locked(spec: dict, output_path, theme: dict = None) -> bool:
    if not isinstance(spec, dict):
        return False
    theme = {**DEFAULT_THEME, **(theme or {})}
    geo = _load_geo()
    if not geo:
        return False
    focus = [c for c in (spec.get("focus_countries") or []) if c in geo]
    if not focus:
        return False  # 国コードが解決できない → 降格
    secondary = [c for c in (spec.get("secondary_countries") or []) if c in geo and c not in focus]
    mtype = spec.get("map_type", "highlight")
    fig = None
    try:
        fig = plt.figure(figsize=(_W_IN, _H_IN), dpi=_DPI)
        fig.patch.set_facecolor(theme["bg"])
        ax = fig.add_axes([0.01, 0.03, 0.98, 0.84])
        ax.set_facecolor("#DCEAF7")  # 海
        ax.axis("off")
        x0, x1, y0, y1 = _resolve_extent(spec, geo, focus + secondary)
        ax.set_xlim(x0, x1)
        ax.set_ylim(y0, y1)
        # 簡易メルカトル風: 緯度方向の歪みを抑える
        mean_lat = max(-80, min(80, (y0 + y1) / 2))
        ax.set_aspect(1.0 / max(0.2, math.cos(math.radians(mean_lat))))
        # 全ての国を描画（その他=グレー / focus=アクセント / secondary=薄アクセント）
        light = _lighten(theme["accent"])
        for iso, info in geo.items():
            if iso in focus:
                color = theme["accent"]
            elif iso in secondary:
                color = light
            else:
                color = "#D7DBE0"
            for ring in info["rings"]:
                xs = [p[0] for p in ring]
                ys = [p[1] for p in ring]
                ax.fill(xs, ys, facecolor=color, edgecolor="white", linewidth=0.4, zorder=Z_SHAPE)
        # ラベル（spec.labels 指定があればそれを、無ければ focus に自動）
        import matplotlib.patheffects as pe
        stroke = [pe.withStroke(linewidth=4, foreground="white")]
        label_targets = []
        if spec.get("labels"):
            for lab in spec["labels"]:
                iso = lab.get("country")
                txt = lab.get("text")
                if iso in geo and txt:
                    label_targets.append((iso, txt))
        else:
            for iso in focus:
                label_targets.append((iso, geo[iso]["name_ja"]))
        map_labels = []  # 衝突回避の対象（国名＋ルート区間ラベル）
        for iso, txt in label_targets:
            px, py = _rep_point(geo[iso], extent=(x0, x1, y0, y1))
            if x0 <= px <= x1 and y0 <= py <= y1:
                t = ax.text(px, py, txt, ha="center", va="center", fontsize=32,
                            fontweight="bold", color=theme["text"], zorder=Z_TEXT,
                            path_effects=stroke,
                            bbox=dict(boxstyle="round,pad=0.12",
                                      facecolor=theme["bg"], edgecolor="none",
                                      alpha=0.72))
                map_labels.append(t)
        # 矢印（route 型）
        if mtype == "route":
            for idx, ar in enumerate(spec.get("arrows") or []):
                a, b = ar.get("from"), ar.get("to")
                if a in geo and b in geo:
                    ax_, ay_ = _rep_point(geo[a], extent=(x0, x1, y0, y1))
                    bx_, by_ = _rep_point(geo[b], extent=(x0, x1, y0, y1))
                    ax.annotate("", xy=(bx_, by_), xytext=(ax_, ay_),
                                arrowprops=dict(arrowstyle="-|>", color=theme["main"],
                                                lw=5, connectionstyle="arc3,rad=0.2",
                                                shrinkA=8, shrinkB=8), zorder=Z_LINE)
                    if ar.get("label"):
                        lx, ly = _route_label_position(
                            ax, ax_, ay_, bx_, by_,
                            offset_px=58,
                            side=1 if idx % 2 == 0 else -1,
                        )
                        t = ax.text(lx, ly, ar["label"],
                                    ha="center", va="center", fontsize=24,
                                    fontweight="bold", color=theme["main"], zorder=Z_TEXT,
                                    path_effects=stroke,
                                    bbox=dict(boxstyle="round,pad=0.18",
                                              facecolor=theme["bg"], edgecolor="none",
                                              alpha=0.82))
                        map_labels.append(t)
        # ラベル同士の重なりを自動解消（密集地で読めなくなるのを防ぐ）
        _deconflict_texts(fig, ax, map_labels)
        _draw_title_and_source(fig, spec, theme)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(str(output_path), dpi=_DPI, facecolor=theme["bg"])
        return True
    except Exception as e:
        print(f"  [renderer map ERROR] {str(e)[:140]}", flush=True)
        return False
    finally:
        if fig is not None:
            plt.close(fig)
        else:
            plt.close("all")
