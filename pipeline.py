#!/usr/bin/env python3
"""メインパイプライン: 4 フェーズ統合

Phase 1: 原稿 → 章/ブロック/センテンス分解（Claude）
Phase 2a: センテンス → 英文画像プロンプト（Claude、並列バッチ）
Phase 2b: Web 画像 URL 取得（Claude Web Search、並列）※オプション
Phase 3: 英文プロンプト → 画像（gpt-image / nanobanana、asyncio 並列）
"""

import csv
import json
import os
import threading
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import image_errors
import photo_mark
from utils import get_anthropic_client, save_json, load_json, SNAPSHOT_IO_LOCK
from splitter import split_manuscript
from prompter import generate_all_prompts, CLAUDE_MODEL as PROMPTER_MODEL
from web_searcher import run_web_search, run_web_search_for_selections
import layout_check
import scene_plan
from router import route_all_sentences, AI_ROUTES, EXTRACT_MODEL
from row_generation import NO_PHOTO, shows_photo
from generator import (
    run_parallel_generation,
    gemini_options,
    gemini_options_label,
    normalize_gemini_image_size,
    normalize_gemini_thinking_level,
    DEFAULT_CONCURRENCY,
    PROVIDER_NANOBANANA,
    PROVIDER_GPT_IMAGE,
    STAND_IN_PHOTO_RULE,
    VALID_PROVIDERS,
)


# zukai_roshia: ロシア解体新書の「図解スタジオと同じ絵」（2026-12-09・zukai_style.py）
VALID_STYLES = ("flat_infographic", "pictogram", "comic", "whiteboard", "soviet_propaganda", "zukai_roshia")
VALID_ROUTE_MODES = ("auto", "all_ai")


def _nap(seconds: float) -> bool:
    """決まった秒数を待つだけ（_wait_or_stop に渡す。待つ相手が無いので、いつも False）。"""
    import time
    time.sleep(seconds)
    return False


class SentencePipeline:
    """センテンス単位の図解生成パイプライン"""

    def __init__(
        self,
        manuscript_text: str,
        output_dir: Path,
        user_instructions: str = "",
        concurrency: int = DEFAULT_CONCURRENCY,
        provider: str = PROVIDER_NANOBANANA,
        openai_quality: str = "medium",
        openai_model: Optional[str] = None,   # gpt-image を使う工程の OpenAI 画像モデル
        gemini_thinking_level: str = "",      # Nano Banana の考える量（空＝Google の既定）
        gemini_image_size: str = "",          # Nano Banana の大きさ（空＝Google の既定 1K）
        style_preset: str = "flat_infographic",
        worldview_desc: str = "",
        verify_diagrams: bool = True,
        channel_id: str = "default",
        anthropic_key: str = "",
        gemini_key: str = "",
        openai_key: str = "",
        character_ref_path: str = "",
        skip_decorative: bool = False,
        web_image_count: int = 0,
        max_diagrams: int = 150,
        route_mode: str = "auto",
        chart_engine: str = "ai",          # v3: render で chart を matplotlib 描画
        chart_ai_restyle: bool = False,    # render したグラフを数字そのままで番組の絵柄に描き直す
        chart_research: bool = False,      # 数字カードの文を、出典のある実データの折れ線・棒にする
        chart_research_max: int = 5,       # 1回の生成で実データを調べる上限（PC経由のAIを取り合わない）
        allow_charts: bool = True,         # False: chart route を diagram に変換する
        map_engine: str = "ai",            # v3: render で map を GeoJSON 描画
        allow_maps: bool = True,           # False: map route を地理関係の図解に変換する
        intro_visual_boost: int = 0,       # 冒頭N文は実写/Web写真/図解を優先
        map_route_limit: int = 0,          # 0なら無制限。超過したmapはrealphotoへ寄せる
        realistic_route_min: int = 0,      # web_photo + realphoto を最低何件まで増やすか
        no_image_text: bool = False,       # True: AI図解/イラストの allowed_terms を空にする
        photo_source: str = "web",         # v3: commons で Wikimedia Commons 限定（権利安全）
        web_search_profile: str = "",      # channel別: primary_media で一次情報/動画/記事を優先
        max_web_image_reuse: int = 2,       # 同じWeb写真/サムネイルの採用上限
        type_providers: Optional[dict] = None,  # route/type別の画像生成モデル上書き
        beat_mode: bool = False,           # v3: ビート単位で重要度加重配分（False=v2均等）
        chars_per_sec: float = 5.5,        # v3: 読み上げ速度（推定タイムコード用）
        chart_theme: Optional[dict] = None,  # v3: チャンネル別チャート/地図配色
        generation_batch_size: int = 0,       # 大量生成を章/ブロック単位で小分けにする
        generation_batch_mode: str = "block",  # block / chapter
        router_concurrency: int = 2,          # Claudeルーター分類の同時数（長文は低めが安定）
        title_override: str = "",           # v3 Step7: final.json の tentative_title
        fact_context: str = "",             # v3 Step7: final.json の検証済み数値・出典
        resume: bool = False,               # 途中で止まったジョブの再開（ディスク上の成果物を再利用）
        build_source_pack: bool = False,    # 制作資料パック（元ネタ動画+一次資料の sources.html/md）を作る
        source_videos_per_chapter: int = 3,  # 章ごとの元ネタ動画の最大収集数
        style_lock: bool = False,           # 世界観の設定文を全イラスト/図解の生成指示に固定する
        allow_ai_realphoto: bool = True,    # False: AI実写風(realphoto)を作らず世界観イラストにする
        realphoto_after_photo: bool = False,  # True: 先に本物の写真を探し、見つからない時だけ AI実写風にする
        style_check: bool = False,          # 検品で画風も判定し、外れた画像を1回だけ作り直す
        limb_check: bool = False,           # 人物の腕・手の崩れを2つのAIで検品し、最大2回作り直す
        coverage_mode: str = "legacy",
        progress_callback: Optional[Callable] = None,
        log_callback: Optional[Callable] = None,
        item_callback: Optional[Callable] = None,
        title_callback: Optional[Callable] = None,
        auto_web_photos: bool = True,
    ):
        self.resume = bool(resume)
        self.build_source_pack = bool(build_source_pack)
        self.coverage_mode = coverage_mode
        self.source_videos_per_chapter = max(1, min(int(source_videos_per_chapter or 3), 5))
        self.manuscript_text = manuscript_text
        self.output_dir = Path(output_dir)
        self.user_instructions = user_instructions
        self.concurrency = concurrency
        self.provider = provider if provider in VALID_PROVIDERS else PROVIDER_NANOBANANA
        self.openai_quality = openai_quality
        self.openai_model = (openai_model or "").strip() or None  # None=generator側の既定(環境変数)
        self.gemini_thinking_level = normalize_gemini_thinking_level(gemini_thinking_level)
        self.gemini_image_size = normalize_gemini_image_size(gemini_image_size)
        self.style_preset = style_preset if style_preset in VALID_STYLES else "flat_infographic"
        self.worldview_desc = worldview_desc or ""
        self.verify_diagrams = bool(verify_diagrams)
        self.channel_id = channel_id or "default"
        self.anthropic_key = anthropic_key or ""
        self.gemini_key = gemini_key or ""
        self.openai_key = openai_key or ""
        self.character_ref_path = character_ref_path or ""
        self.skip_decorative = skip_decorative
        self.auto_web_photos = auto_web_photos
        self.web_image_count = max(0, min(web_image_count, 200)) if auto_web_photos else 0
        self.max_diagrams = max(1, min(max_diagrams, 300))
        self.route_mode = route_mode if route_mode in VALID_ROUTE_MODES else "auto"
        self.chart_engine = (chart_engine or "ai").strip()  # "render" で matplotlib 描画
        self.chart_ai_restyle = bool(chart_ai_restyle)
        self.chart_research = bool(chart_research)
        self.chart_research_max = max(0, min(int(chart_research_max or 0), 10))
        self.allow_charts = bool(allow_charts)
        self.map_engine = (map_engine or "ai").strip()       # "render" で GeoJSON 描画
        self.allow_maps = bool(allow_maps)
        self.intro_visual_boost = max(0, min(int(intro_visual_boost or 0), 30))
        self.map_route_limit = max(0, min(int(map_route_limit or 0), 60))
        self.realistic_route_min = max(0, min(int(realistic_route_min or 0), 180))
        self.no_image_text = bool(no_image_text)
        self.photo_source = (photo_source or "web").strip()  # "commons" で Commons 限定
        self.web_search_profile = (web_search_profile or "").strip()
        self.max_web_image_reuse = max(1, min(int(max_web_image_reuse or 2), 10))
        self.type_providers = {
            str(k): str(v) for k, v in (type_providers or {}).items()
            if str(v) in VALID_PROVIDERS
        }
        self.beat_mode = bool(beat_mode)                     # v3: ビート加重配分
        self.chars_per_sec = float(chars_per_sec or 5.5)
        self.chart_theme = chart_theme or None
        self.generation_batch_size = max(0, min(int(generation_batch_size or 0), 120))
        self.generation_batch_mode = generation_batch_mode if generation_batch_mode in ("block", "chapter") else "block"
        self.router_concurrency = max(1, min(int(router_concurrency or 2), 4))
        self.title_override = (title_override or "").strip()   # v3 Step7
        self.fact_context = (fact_context or "").strip()       # v3 Step7
        # 世界観ロック: 世界観モードOFF（設定文が空）のジョブではロックも掛けない
        self.style_lock = bool(style_lock) and bool(self.worldview_desc.strip())
        self.style_lock_text = self.worldview_desc.strip() if self.style_lock else ""
        self.allow_ai_realphoto = bool(allow_ai_realphoto)
        self.realphoto_after_photo = bool(realphoto_after_photo) and self.allow_ai_realphoto
        # 画風チェックは「基準画像（先生キャラ）と世界観ロックの設定文」が揃うときだけ
        self.limb_check = bool(limb_check)
        self.style_check = (bool(style_check) and self.style_lock and bool(self.character_ref_path)
                            and Path(self.character_ref_path).exists())
        self.progress_callback = progress_callback or (lambda phase, msg, pct: None)
        self.log_callback = log_callback or (lambda *a, **kw: None)
        self.item_callback = item_callback or (lambda info: None)
        self.title_callback = title_callback or (lambda title, **more: None)

        self.images_dir = self.output_dir / "images"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)

        self._rows_state: dict = {}
        self._rows_lock = threading.Lock()
        self._closed = False  # 終わった回。裏に残った処理は、もう記録を書かない
        self._photo_gate = threading.Lock()  # 見つかった写真を使うかを決める間の鍵

    def _apply_intro_visual_boost(self, rows: list, routes: dict) -> int:
        """冒頭だけ視聴維持優先で、実写/Web写真/図解に寄せる。

        図解で説明に入る前に、実写・Web写真で「現実の話」感を出すための補正。
        内容のない繋ぎも、冒頭では薄い実写背景として使えるようにする。
        """
        if self.intro_visual_boost <= 0:
            return 0

        changed = 0
        physical_words = (
            "ロシア", "ソ連", "ベラルーシ", "ウクライナ", "欧州", "EU", "NATO",
            "国境", "地図", "経由", "ルート", "進軍", "軍", "都市", "街", "施設",
            "パイプライン", "港", "鉄道", "デモ", "抗議", "会談", "大統領", "写真",
            "映像", "戦争", "侵攻", "歴史", "崩壊"
        )
        map_words = ("地図", "地理", "国境線", "位置関係", "領土", "ルート図", "地政学")
        web_words = ("大統領", "首相", "会談", "演説", "写真", "映像", "崩壊", "デモ", "抗議")

        for r in rows[:self.intro_visual_boost]:
            no = r["no"]
            rt = routes.get(no, {})
            current = rt.get("route", "")
            if current in ("web_photo", "realphoto") or (self.allow_maps and current == "map"):
                continue
            text = f"{r.get('chapter_title','')} {r.get('block_text','')} {r.get('sentence','')}"
            compact = text.replace(" ", "")
            if any(w in compact for w in map_words):
                new_route = "map" if self.allow_maps else "diagram"
            elif any(w in compact for w in web_words):
                new_route = "web_photo"
            elif current in ("skip", "diagram", "illustration", "chart") or any(w in compact for w in physical_words):
                new_route = "realphoto"
            else:
                continue
            routes[no] = {
                **rt,
                "route": new_route,
                "reason": f"冒頭{self.intro_visual_boost}文は実写/Web写真/図解優先",
                "search_query": (r.get("sentence", "") or "")[:30] if new_route == "web_photo" else "",
                "topic": (r.get("sentence", "") or "")[:18] if new_route == "web_photo" else "",
                "importance": max(3, int(rt.get("importance", 3) or 3)),
                "beat": "new",
            }
            changed += 1
        if changed:
            self._log(
                "router",
                f"冒頭実写ブースト: {changed} 件を実写/Web写真/図解へ補正",
                f"intro_visual_boost={self.intro_visual_boost}"
            )
        return changed

    def _disable_map_routes(self, rows: list, routes: dict) -> int:
        """map を使わず、位置関係を説明するシンプルな図解へ変換する。"""
        if self.allow_maps:
            return 0
        changed = 0
        row_by_no = {r["no"]: r for r in rows}
        for no, rt in routes.items():
            if rt.get("route") != "map":
                continue
            row = row_by_no.get(no, {})
            rt["route"] = "diagram"
            rt["engine"] = "ai"
            rt["reason"] = "地図なし設定: 位置関係・ルート・勢力圏をシンプル図解で表現"
            rt["visual_hint"] = (
                "Use a clean relationship/route diagram instead of a geographic map: "
                "boxes, arrows, region labels, corridors, and influence zones; no map outlines."
            )
            changed += 1
            self._update_row(
                no,
                route="diagram",
                engine="ai",
                route_reason=rt["reason"],
                visual_hint=rt["visual_hint"],
                sentence=row.get("sentence", ""),
            )
        if changed:
            self._log(
                "router",
                f"地図なし設定: map {changed} 件を位置関係図解へ変換",
                "地図のごちゃつきを避け、矢印・ラベル・領域ブロックで説明します",
            )
        return changed

    def _limit_map_routes(self, rows: list, routes: dict) -> int:
        """地図が多すぎる時は、位置関係の説明に必要なものだけ残す。"""
        if self.map_route_limit <= 0:
            return 0

        row_by_no = {r["no"]: r for r in rows}
        map_items = []
        strong_terms = ("地図", "地理", "国境線", "位置関係", "領土", "ルート図", "地政学")
        weak_terms = ("経由", "進軍", "EU", "NATO", "欧州", "ロシア", "ウクライナ", "ベラルーシ")
        for no, rt in routes.items():
            if rt.get("route") != "map":
                continue
            r = row_by_no.get(no, {})
            text = f"{r.get('chapter_title','')} {r.get('block_text','')} {r.get('sentence','')}"
            compact = text.replace(" ", "")
            score = int(rt.get("importance", 3) or 3)
            score += sum(3 for w in strong_terms if w in compact)
            score += sum(1 for w in weak_terms if w in compact)
            map_items.append((score, no))

        if len(map_items) <= self.map_route_limit:
            return 0

        keep = {no for _, no in sorted(map_items, reverse=True)[:self.map_route_limit]}
        changed = 0
        for _, no in map_items:
            if no in keep:
                continue
            rt = routes[no]
            rt["route"] = "realphoto"
            rt["reason"] = "地図枚数上限により実写風へ変換"
            rt["engine"] = "ai"
            changed += 1
        self._log(
            "router",
            f"地図比率調整: map {changed} 件を realphoto に変換",
            f"map_route_limit={self.map_route_limit}"
        )
        return changed

    def _boost_realistic_routes(self, rows: list, routes: dict) -> int:
        """実写・Web写真比率を増やす。既存の地図/Web/実写は尊重する。"""
        if self.realistic_route_min <= 0:
            return 0

        current = sum(1 for rt in routes.values() if rt.get("route") in ("web_photo", "realphoto"))
        need = self.realistic_route_min - current
        if need <= 0:
            return 0

        web_words = (
            "大統領", "首相", "会談", "演説", "写真", "映像", "デモ", "抗議", "崩壊",
            "選挙", "軍事施設", "歴史写真", "ニュース", "発表", "記者会見", "条約"
        )
        real_words = (
            "ロシア", "ソ連", "ベラルーシ", "ウクライナ", "欧州", "EU", "NATO",
            "軍", "都市", "街", "施設", "パイプライン", "港", "鉄道", "戦争",
            "侵攻", "歴史", "経済", "エネルギー", "国境"
        )
        candidates = []
        for r in rows:
            no = r["no"]
            rt = routes.get(no, {})
            route = rt.get("route", "")
            if route in ("web_photo", "realphoto", "map"):
                continue
            if route not in ("diagram", "illustration", "chart", "skip", ""):
                continue
            text = f"{r.get('chapter_title','')} {r.get('block_text','')} {r.get('sentence','')}"
            compact = text.replace(" ", "")
            web_score = sum(3 for w in web_words if w in compact)
            real_score = sum(1 for w in real_words if w in compact)
            score = web_score + real_score + int(rt.get("importance", 3) or 3)
            if score <= 2:
                continue
            target = "web_photo" if web_score >= 3 else "realphoto"
            candidates.append((score, no, target))

        changed = 0
        for _, no, target in sorted(candidates, reverse=True)[:need]:
            r = next((row for row in rows if row["no"] == no), {})
            rt = routes.get(no, {})
            routes[no] = {
                **rt,
                "route": target,
                "reason": f"実写/Web写真比率を増やす設定（最低{self.realistic_route_min}件）",
                "search_query": (r.get("sentence", "") or "")[:30] if target == "web_photo" else rt.get("search_query", ""),
                "topic": (r.get("sentence", "") or "")[:18] if target == "web_photo" else rt.get("topic", ""),
                "importance": max(3, int(rt.get("importance", 3) or 3)),
                "beat": "new",
            }
            changed += 1
        if changed:
            self._log(
                "router",
                f"実写/Web写真ブースト: {changed} 件を web_photo/realphoto へ補正",
                f"realistic_route_min={self.realistic_route_min}"
            )
        return changed

    def _realphoto_fallback_route(self, entry=None) -> str:
        """写真が見つからない場面に、AI が代わりに描く種類。

        AI実写風を作らないチャンネルは世界観イラスト。先に写真を探すチャンネルは、実写風が合う場面（ai_photo）だけ実写風。
        特定の人物・出来事の写真が無い時まで実写風にすると、本物の写真に見える絵ができてしまう。
        """
        if not self.allow_ai_realphoto or (self.realphoto_after_photo and not (entry or {}).get("ai_photo")):
            return "illustration"
        return "realphoto"

    def _apply_web_photo_policy(self, routes: dict) -> None:
        """Apply last, including cached routes and intro/realism overrides."""
        if self.auto_web_photos:
            return
        for entry in routes.values():
            if entry.get("route") == "web_photo":
                entry.update(route="diagram", engine="ai", reason="Web写真オフのため図解で説明",
                             search_query="", topic="")

    def _apply_realphoto_policy(self, routes: dict) -> int:
        """allow_ai_realphoto=False のチャンネルで、realphoto を世界観イラストへ変える。

        本物の写真が必要な文は web_photo（Commons/Web）のまま残す。AIの実写風は
        フラットなイラストと混ざるとタッチの差が大きく、人物は違和感も出やすい
        （2026-09-25 カラクリ経済学: 実写風は本物の写真かフラットなイラストへ差し替えられていた）。
        boost 等の後処理のあとに呼ぶ（後処理が realphoto を足しても必ず変換される）。

        realphoto_after_photo のチャンネル（2026-12-24 カラクリ経済学）では、実写風が合う場面を先に写真探しへ回し、
        見つからない時だけ AI の実写風にする。写真と実写風を合わせて画像の2割（PHOTO_SHARE）を超える分は、イラスト。
        """
        if self.allow_ai_realphoto and not self.realphoto_after_photo:
            return 0
        look_for = self._scenes_for_photos(routes) if self.realphoto_after_photo else set()
        for no in look_for:
            routes[no].update(route="web_photo", engine="ai", ai_photo=True, search_query="", topic="",
                              reason=f"{routes[no].get('reason', '')}（先に写真を探し、無ければAI実写風）".strip())
        if look_for:
            self._log("router", f"実写が合う {len(look_for)} 件は、先に本物の写真を探します",
                      "見つからない時だけ、AIの実写風（「イメージ」と入ります）を作ります")
        changed = 0
        for no, rt in routes.items():
            if rt.get("route") != "realphoto":
                continue
            rt["route"] = "illustration"
            rt["engine"] = "ai"
            rt["reason"] = (f"{rt.get('reason', '')}" + ("（写真と実写風は2割まで→世界観イラスト）" if self.realphoto_after_photo
                                                         else "（AI実写風なし設定→世界観イラスト）")).strip()
            changed += 1
        if changed:
            self._log(
                "router",
                (f"写真と実写風の割合: 残りの realphoto {changed} 件は世界観イラストにします" if self.realphoto_after_photo
                 else f"AI実写風なし設定: realphoto {changed} 件を世界観イラストへ変換"),
                "本物の写真が必要な文は Web写真（Commons）のまま使います",
            )
        return changed

    PHOTO_SHARE = 0.2  # 写真と実写風を合わせた割合の上限。世界観のイラストと図解が主役のままになるように

    def _scenes_for_photos(self, routes: dict) -> set:
        """実写風が合う場面のうち、先に本物の写真を探すもの。重要な場面から、同じ重要度なら動画の全体から均等に選ぶ。"""
        room = (min(self.web_image_count, round(min(self.max_diagrams, len(routes)) * self.PHOTO_SHARE))
                - sum(rt.get("route") == "web_photo" for rt in routes.values()))
        levels: dict = {}
        for no in sorted(no for no, rt in routes.items() if rt.get("route") == "realphoto"):
            levels.setdefault(int(routes[no].get("importance", 3) or 3), []).append({"no": no})
        chosen: set = set()
        for level in sorted(levels, reverse=True):
            chosen |= self._select_evenly_distributed(levels[level], room - len(chosen))
        return chosen

    def _remove_image_text_terms(self, rows_with_prompts: list) -> int:
        """文字なし運用のチャンネルでは、画像内テキスト許可語を全部消す。"""
        if not self.no_image_text:
            return 0
        changed = 0
        for r in rows_with_prompts:
            if r.get("allowed_terms"):
                r["allowed_terms"] = []
                changed += 1
        if changed:
            self._log("prompter", f"文字なし設定: allowed_terms {changed} 件を空にしました")
        return changed

    def _attach_diagram_context(self, prompt_rows: list, all_rows: list, window: int = 2) -> list:
        """図解設計だけに使う前後文脈を付与する。画像内ラベルは sentence 側で制限する。"""
        if not prompt_rows or not all_rows:
            return prompt_rows
        ordered = sorted(all_rows, key=lambda r: int(r.get("no", 0) or 0))
        index_by_no = {int(r.get("no", 0) or 0): i for i, r in enumerate(ordered)}
        out = []
        changed = 0
        for r in prompt_rows:
            rr = dict(r)
            route = rr.get("route") or rr.get("type")
            no = int(rr.get("no", 0) or 0)
            if route == "diagram" and no in index_by_no:
                i = index_by_no[no]
                start = max(0, i - window)
                end = min(len(ordered), i + window + 1)
                lines = []
                for ctx in ordered[start:end]:
                    marker = "対象" if int(ctx.get("no", 0) or 0) == no else "前後"
                    sent = (ctx.get("sentence") or "").strip()
                    if sent:
                        lines.append(f"{marker}#{ctx.get('no')}: {sent}")
                if lines:
                    rr["diagram_context"] = "\n".join(lines)
                    changed += 1
            out.append(rr)
        if changed:
            self._log("prompter", f"図解設計用の前後文脈を付与: {changed} 件", "前後2文を構造理解に使用")
        return out

    # ---- ヘルパ ----
    def _log(self, category: str, message: str, detail: str = ""):
        print(f"  [{category}] {message}" + (f" - {detail}" if detail else ""), flush=True)
        if self._closed:
            return
        try:
            self.log_callback(category, message, detail)
        except Exception:
            pass

    def _progress(self, phase: int, message: str, percent: int):
        print(f"  [Phase {phase}] {message} ({percent}%)", flush=True)
        try:
            self.progress_callback(phase, message, percent)
        except Exception:
            pass

    def _stopped(self) -> bool:
        """利用者がこの回を止めたか（止めた後に残った裏の処理からも、止まったと分かる）。"""
        import job_control
        return self._closed or job_control.requested(self.output_dir)

    def _stop_point(self):
        """工程の区切り。止めた回はここで抜ける（作り終えた分は残り、「残りの生成を再開」で続きを作れる）。

        _progress の中で止めようとしても、通知の失敗として握りつぶされて最後まで進み、作り残しがあるのに
        完了扱いになっていた（2026-12-22）。try/except の中には置かない（途中の except に飲まれる）。
        """
        if self._stopped():
            import job_control
            raise job_control.JobCancelled()

    @staticmethod
    def _stop_if_ai_is_silent(step: str, unanswered: int, total: int):
        """AI に頼めなかった文が半分を超えたら、有料の画像を作る前に止める（2026-12-23）。

        以前は、社長の PC（AI の中継）が応答しない時も、機械の決まりの振り分けと簡易の指示文のまま
        全部の画像を描いていた。使えない絵に費用がかかり、直しも1枚ずつになる。止めた回は、できている
        工程を残して再開できる。答えの中身が崩れただけの時は、今までどおり簡易の指示文で進める。
        """
        if total and unanswered * 2 > total:
            raise RuntimeError(f"{step}のAIが応答しなかったため、画像を作る前に止めました（{total} 文のうち {unanswered} 文）。"
                               "少し時間をおいて「残りの生成を再開」を押すと、続きから作れます。")

    @staticmethod
    def _stop_if_no_room(results: list):
        """保存先の空きが無くなったら、残りを「描けなかった」で終えず、再開できる形で止める（2026-12-23）。"""
        from image_files import STORAGE_FULL
        if any(r.get("error") == STORAGE_FULL for r in results):
            raise RuntimeError(image_errors.NO_ROOM)

    def _wait_or_stop(self, wait_a_moment, seconds) -> bool:
        """wait_a_moment(秒) が真を返すまで待つ。止めた回はすぐ抜ける。戻り値は、待っていた物が終わったか。"""
        import time as _time
        end = _time.monotonic() + seconds
        while True:
            self._stop_point()
            left = end - _time.monotonic()
            if wait_a_moment(max(0.0, min(1.0, left))):
                return True
            if left <= 0:
                return False

    def _update_row(self, no: int, **fields):
        with self._rows_lock:
            r = self._rows_state.get(no, {})
            r.update(fields)
            self._rows_state[no] = r
        self._dump_snapshot()
        try:
            self.item_callback({"no": no, **fields})
        except Exception:
            pass

    def _dump_snapshot(self):
        with self._rows_lock:
            rows = sorted(self._rows_state.values(), key=lambda x: x.get("no", 0))
        snapshot = {
            "rows": rows,
            "updated_at": datetime.now().isoformat(),
        }
        # 再生成エンドポイント（_update_regen_snapshot）と同じファイルを書くため、
        # 共有ロックで書き込みを直列化（同時書き込みによる更新消失を防ぐ）
        with SNAPSHOT_IO_LOCK:
            if self._closed:
                return  # 終わった回の裏の処理が、その後の記録を古い内容で上書きしない
            try:
                save_json(self.output_dir / "rows_progress.json", snapshot, indent=None)
            except Exception:
                pass

    # ---- 画像配置ロジック ----
    def _wants_image(self, r) -> bool:
        """この文を今回のジョブで画像化するか。

        beat_mode=True のとき allocator が選んだ display=image の文のみ。
        False は v2（全候補→均等間引きに委ねる）。
        """
        if self.beat_mode:
            return r.get("display") == "image"
        return True

    def _existing_image(self, no, named="") -> str:
        """再開用: その文の生成済み画像がディスクにあればファイル名を返す。

        named は記録にあるファイル名。AI の絵（1.png）の後に写真（1.jpg）を選んだ場面は両方が残っているので、先に見る。
        サイズだけで判断せず、画像の構造とピクセルを最後まで読み取る。
        書き込み途中の画像は元バイトを退避し、残りの生成対象に戻す。
        """
        for name in dict.fromkeys([Path(str(named or "")).name, *(f"{no}.{ext}" for ext in ("png", "jpg", "jpeg", "webp"))]):
            p = self.images_dir / name
            if name and p.is_file():
                from image_files import is_complete_image, archive_incomplete_image
                if is_complete_image(p):
                    return p.name
                # A failed archive must stop recovery before the original is replaced.
                archive_incomplete_image(p, self.output_dir)
                self._log("resume", f"№{no} の不完全な画像を退避しました。再生成します")
        return ""

    def _finished_rows(self) -> dict:
        """再開用: 前回できあがった行の記録（見直しの結果・グラフの版・写真の代わりに描いた印）を、画像のある行だけ返す。

        消してしまうと、合格した絵をもう一度見直し、1回だけの描き直しを再開のたびに繰り返し、
        写真の代わりに AI が描いた絵を「Web写真」と取り違える。

        人が直した場面（hand_fixed）は、その後の作り直しに失敗した時も、画像なしにした時も、人が決めた形のまま返す。
        """
        rows = (load_json(self.output_dir / "rows_progress.json", {}) or {}).get("rows") or []
        finished = {}
        for r in rows:
            mine = bool(r.get("hand_fixed"))
            if mine and r.get("route") == "skip":
                finished[r["no"]] = r
            elif r.get("filename") and (mine or r.get("status") == "ok") \
                    and self._existing_image(r["no"], r["filename"]) == r["filename"]:
                finished[r["no"]] = {**r, "status": "ok", "error": ""} if mine else r
        return finished

    @staticmethod
    def _review_settled(row: dict) -> bool:
        """見直しが済んだ絵か（人が直した絵・合格・描き直しても残った点がある）。再開しても見直さない。

        腕・手の検品まで進んだ絵（limb_checked）の注意も残す。見直すと、直らなかった腕の注意が「合格」に変わっていた。
        """
        status = row.get("verify_status")
        return (bool(row.get("hand_fixed")) or status == "pass"
                or (status == "needs_fix" and bool(row.get("verify_fixed") or row.get("limb_checked") or "style_fixed" in row)))

    def _force_high_coverage_images(self, rows: list, routes: dict) -> int:
        """大量生成指定では、beat/skip による減りすぎを補正する。

        通常の50枚/150枚生成では「重要なビートだけ画像化」が自然だが、
        250〜300枚指定ではユーザー期待は「ほぼ全文に画像を付ける」こと。
        そのため display=hold/none や route=skip も、上限に届くまで画像対象へ戻す。
        """
        if getattr(self, "coverage_mode", "legacy") == "scene" or not self.beat_mode or not rows:
            return 0

        total = len(rows)
        high_coverage_requested = self.max_diagrams >= 250 or self.max_diagrams >= int(total * 0.85)
        if not high_coverage_requested:
            return 0

        target = min(self.max_diagrams, total)
        current = [r for r in rows if r.get("display") == "image"]
        missing = target - len(current)
        if missing <= 0:
            return 0

        candidates = [r for r in rows if r.get("display") != "image"]
        chosen_nos = self._select_evenly_distributed(candidates, missing)
        changed = 0
        for r in rows:
            no = r["no"]
            if no not in chosen_nos:
                continue
            r["display"] = "image"
            rt = routes.setdefault(no, {})
            if rt.get("route") == "skip":
                rt["route"] = "illustration"
                rt["reason"] = "300枚級の大量生成指定のため、skipを画像化対象へ補正"
                r["route"] = "illustration"
                r["route_reason"] = rt["reason"]
            self._update_row(
                no,
                display="image",
                route=r.get("route", rt.get("route", "illustration")),
                route_reason=r.get("route_reason", rt.get("reason", "")),
                status="pending",
            )
            changed += 1

        if changed:
            self._log(
                "allocator",
                f"大量生成補正: {changed} 文を画像対象へ追加（目標 {target} 枚）",
                "300枚指定時に skip/hold で画像数が減りすぎる問題を防ぎます",
            )
        return changed

    def _draws_every_scene(self) -> bool:
        """選んだ枚数まで、どの場面にも絵を付けるチャンネル（日本カラクリ経済学）か。

        途中から再開する回・描けなかった絵だけを描く回は、始めた時の配分のまま（前からある回に、急に何十枚も足さない）。
        """
        if self.coverage_mode != "scene" or not self.beat_mode:
            return False
        before = load_json(self.output_dir / "allocation.json", {}) if self.resume else {}
        # 途中の回は、始めた時の配分に従う（SCENE_PLAN=off に戻した後の再開で、描いた絵の場面を「前の絵を続ける」にしない）
        return bool(before.get("every_scene")) if before else scene_plan.enabled(self.style_lock_text)

    def _fill_scenes(self, rows: list, routes: dict, alloc: dict) -> int:
        """選んだ枚数に届くまで、「前の絵を続ける」「絵なし」になった場面にも絵を付ける。

        話のまとまりごとに1枚の配分だけだと、300枚を選んだ「消費税」でも265場面のうち141枚しか描かなかった。残りの場面には、
        人があとから1枚ずつ別の絵を作っていた（「消費税」124場面のうち111・「ステルス値上げ」187場面のうち162）。
        重要な場面から足し、同じ重要度の途中で枚数が尽きる時は、動画の全体から均等に選ぶ。
        登録のお願いなどの決まり文句には足さない（2本とも、人は定型の動画と写真を使っていた）。
        """
        room = self.max_diagrams - sum(a["display"] == "image" for a in alloc.values())
        levels: dict = {}
        for r in rows:
            a = alloc[r["no"]]
            if (a["display"] != "image" and not (self.skip_decorative and r.get("route") == "skip")
                    and not scene_plan.FIXED_LINE.search(r["sentence"].strip())):
                levels.setdefault(a["importance"], []).append(r)
        added: set = set()
        for level in sorted(levels, reverse=True):
            added |= self._select_evenly_distributed(levels[level], room - len(added))
        for r in rows:
            if r["no"] not in added:
                continue
            alloc[r["no"]]["display"] = "image"
            if r.get("route") == "skip":  # つなぎの文。人は、先生が語りかける絵や、短い言葉の絵を付けていた
                r["route"], r["route_reason"] = "illustration", "つなぎの文にも絵を付ける"
                routes[r["no"]].update(route=r["route"], reason=r["route_reason"])
                self._update_row(r["no"], route=r["route"], route_reason=r["route_reason"])
        return len(added)

    @staticmethod
    def _select_evenly_distributed(candidates: list, max_count: int) -> set:
        """候補センテンスから max_count 個を全文均等に間引いて選定する。

        - 候補数 <= max_count: 全部選ぶ
        - 候補数 > max_count: 順序を保ったまま等間隔でサンプリング
          例: 候補 250, max 50 → 5 ステップごとに 1 つ選ぶ
              実装は浮動小数演算で「最も均等な分布」を実現

        戻り値: 選定された row["no"] の set
        """
        n_cand = len(candidates)
        if n_cand == 0 or max_count <= 0:
            return set()
        if n_cand <= max_count:
            return {r["no"] for r in candidates}

        # 等間隔サンプリング: index i (0..max-1) → round((i + 0.5) * n / max)
        # (i + 0.5) を使うことで「先頭・末尾に寄らず中央付近にも均等配置」される
        step = n_cand / max_count
        selected: set = set()
        for i in range(max_count):
            idx = int((i + 0.5) * step)
            if idx >= n_cand:
                idx = n_cand - 1
            selected.add(candidates[idx]["no"])

        # 万一重複でズレた分を補充（小さい数なので O(n) で十分）
        if len(selected) < max_count:
            for r in candidates:
                if r["no"] not in selected:
                    selected.add(r["no"])
                    if len(selected) >= max_count:
                        break

        return selected

    @classmethod
    def _chunk_generation_targets(cls, targets: list, batch_size: int, mode: str = "block") -> list:
        """章/ブロック境界をなるべく保ちながら画像生成対象を小分けする。"""
        if not targets:
            return []
        if mode == "chapter":
            chapter_chunks = []
            current = []
            current_chapter = targets[0].get("chapter_index")
            for t in targets:
                chapter = t.get("chapter_index")
                if current and chapter != current_chapter:
                    chapter_chunks.extend(cls._chunk_generation_targets(current, batch_size, mode="block"))
                    current = []
                current.append(t)
                current_chapter = chapter
            if current:
                chapter_chunks.extend(cls._chunk_generation_targets(current, batch_size, mode="block"))
            return chapter_chunks

        if batch_size <= 0 or len(targets) <= batch_size:
            return [targets]

        chunks = []
        current = []
        current_chapter = None
        current_block = None

        for t in targets:
            chapter = t.get("chapter_index")
            block = t.get("block_index")
            boundary_changed = (
                current
                and (chapter != current_chapter or block != current_block)
            )
            if current and len(current) >= batch_size and boundary_changed:
                chunks.append(current)
                current = []

            current.append(t)
            current_chapter = chapter
            current_block = block

            # 1つのブロック/章が大きすぎる場合でも、batch_size の約1.5倍で必ず切る。
            if len(current) >= int(batch_size * 1.5):
                chunks.append(current)
                current = []
                current_chapter = None
                current_block = None

        if current:
            chunks.append(current)
        return chunks

    @staticmethod
    def _web_image_dedupe_key(info: dict) -> str:
        """Web写真の重複判定キー。サムネがあれば画像単位、無ければ出典単位で見る。"""
        key = (
            info.get("thumb_url")
            or info.get("source_url")
            or info.get("commons_page_url")
            or ""
        )
        return key.strip().lower()

    def _provider_for_target(self, target: dict) -> str:
        """画像タイプ別 provider。未指定ならジョブ全体の provider を使う。"""
        return self.type_providers.get(target.get("type", ""), self.provider)

    def _group_by_provider(self, targets: list) -> list:
        """作り直し等を、最初の生成と同じ provider ごとにまとめる（順序は保つ）。"""
        groups: dict = {}
        for t in targets:
            groups.setdefault(self._provider_for_target(t), []).append(t)
        return list(groups.items())

    # ===== 世界観ロックの画風チェック =====
    # 1ジョブで画風のために作り直す上限。判定がずれても費用が膨らまないようにする。
    STYLE_FIX_MAX = 30

    def _style_check_kwargs(self) -> dict:
        """verify_image に渡す画風チェックの引数（無効なら空）。"""
        if not self.style_check:
            return {}
        return {"style_reference_path": self.character_ref_path, "style_rules": self.style_lock_text}

    @staticmethod
    def _style_fix_hint(verdict: dict) -> str:
        issue = (verdict.get("style_issue") or "").strip()
        return ("The previous image did not match the channel art style"
                + (f" (reviewer note in Japanese: {issue})" if issue else "")
                + ". Redraw this scene strictly in the CHANNEL ART STYLE.")

    @staticmethod
    def _verdict_reason(verdict: dict) -> str:
        """一覧の⚠に出す理由。画風の指摘は「画風:」を付けて意味の指摘と分ける。"""
        parts = []
        if verdict.get("style_ok") is False:
            score = verdict.get("style_score")
            parts.append(f"画風{f'（{score}/5点）' if score else ''}: {verdict.get('style_issue') or '世界観と違う'}")
        if not verdict.get("ok", True) and verdict.get("reason"):
            parts.append(verdict["reason"])
        return " / ".join(parts)[:120]

    @staticmethod
    def _verdict_tags(verdict: dict) -> list:
        tags = list(verdict.get("issue_tags") or [])
        if verdict.get("style_ok") is False and "style_mismatch" not in tags:
            tags.append("style_mismatch")
        return tags[:6]

    # 一時的な失敗で描けなかった絵の、自動の描き直し
    REDO_WAIT = 20.0  # 秒。混み合いが引くのを待つ
    REDO_FLOOR = 6    # この枚数か全体の4分の1を超えて失敗していたら、画像AI側の不調とみて描き直さない

    def _redo_brief_failures(self, results: list, targets: list, draw, concurrency: int) -> list:
        """混雑・時間切れ・通信切れで描けなかった絵だけを、もう1回だけ描く（2026-12-23）。

        以前は1回失敗するとそのまま「生成失敗」で残り、終わった後に人が1枚ずつ作り直していた。
        安全の決まりで断られた絵・鍵や上限の問題は、描き直しても同じなので対象にしない。
        """
        by_no = {t["index"]: t for t in targets}
        again = {r["index"]: r for r in results
                 if not r.get("success") and r.get("index") in by_no and image_errors.brief(r.get("error"))}
        if not again or self._stopped():
            return results
        if len(again) > max(self.REDO_FLOOR, len(results) // 4):
            self._log("generator", f"描けなかった絵が {len(again)} 枚と多いため、自動の描き直しは行いません",
                      "画像AI側の不調かもしれません。時間をおいて「表示中の失敗・要確認を作り直す」をお試しください")
            return results
        self._log("generator", f"一時的な失敗で描けなかった {len(again)} 枚を、もう1回だけ描き直します",
                  "、".join(f"№{no}: {str(r.get('error') or '')[:40]}" for no, r in list(again.items())[:8]))
        self._progress(3, f"描けなかった {len(again)} 枚を、もう1回だけ描き直しています...", 85)
        self._wait_or_stop(lambda seconds: _nap(seconds), self.REDO_WAIT)

        def on_event(info: dict):
            update = {"status": info.get("status", ""), "error": info.get("error") or ""}
            if update["status"] == "ok":
                update["filename"] = info.get("filename")
            self._update_row(info.get("index", 0), **update)

        redone = {}
        for provider, group in self._group_by_provider([by_no[no] for no in again]):
            self._stop_point()
            for result in draw(provider, group, max(1, concurrency // 2), on_event):
                redone[result.get("index")] = result
        done = sum(1 for r in redone.values() if r.get("success"))
        self._log("generator", f"描き直し完了: {done} 枚できました" + (f"・{len(again) - done} 枚は描けませんでした" if done < len(again) else ""))
        return [redone.get(r.get("index"), r) if r.get("index") in again else r for r in results]

    def _save_generation_checkpoint(self, batch_idx: int, total_batches: int, batch_targets: list, batch_results: list):
        """章/ブロック単位の生成完了をディスクへ保存する。途中停止時の確認材料にする。"""
        with self._rows_lock:
            rows_snapshot = sorted(self._rows_state.values(), key=lambda x: x.get("no", 0))
        chapter_title = batch_targets[0].get("section", "") if batch_targets else ""
        payload = {
            "batch_index": batch_idx,
            "total_batches": total_batches,
            "chapter_title": chapter_title,
            "target_nos": [t.get("index") for t in batch_targets],
            "success": sum(1 for r in batch_results if r.get("success")),
            "failed": sum(1 for r in batch_results if not r.get("success")),
            "results": batch_results,
            "rows": rows_snapshot,
            "saved_at": datetime.now().isoformat(),
        }
        checkpoint_dir = self.output_dir / "checkpoints"
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        save_json(checkpoint_dir / f"generation_batch_{batch_idx:03d}.json", payload)
        save_json(self.output_dir / "latest_generation_checkpoint.json", payload)

    def _gemini_options(self) -> dict:
        """Nano Banana の考える量・大きさ（選んだ時だけ run_parallel_generation へ渡す）。"""
        return gemini_options(self.gemini_thinking_level, self.gemini_image_size)

    @staticmethod
    def _provider_label(provider: str, openai_quality: str = "medium") -> str:
        if provider == PROVIDER_NANOBANANA:
            return "nanobanana (Gemini)"
        if provider == PROVIDER_GPT_IMAGE:
            return f"gpt-image ({openai_quality})"
        return provider

    def _load_route_feedback(self, limit: int = 12) -> list:
        """v3 Step5: 過去の「ルート違い」フィードバックを読み、ルーターに渡す few-shot を作る。

        route_feedback.jsonl（output ルート直下＝全ジョブ共通）から、同じチャンネルの
        記録だけを新しい順に最大 limit 件返す。ファイルが無い／壊れていても落とさない。
        """
        fb_path = self.output_dir.parent / "route_feedback.jsonl"
        if not fb_path.exists():
            return []
        records = []
        try:
            with open(fb_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("channel_id", "default") != self.channel_id:
                        continue
                    if rec.get("sentence") and rec.get("correct_route"):
                        records.append(rec)
        except Exception:
            return []
        # 新しい順（末尾優先）に limit 件
        return records[-limit:]

    # ---- メインフロー ----
    def run(self) -> dict:
        try:
            return self._run_stages()
        finally:
            # 裏に残った写真探しが、再開した回の記録や、完成した後に人が直した記録を古い内容で上書きしないよう閉じる
            with self._photo_gate, SNAPSHOT_IO_LOCK:
                self._closed = True

    def _run_stages(self) -> dict:
        # チャンネル別キーがあれば優先、無ければ共通（環境変数）
        client = get_anthropic_client(self.anthropic_key)
        gemini_key = (self.gemini_key or "").strip() or os.environ.get("GEMINI_API_KEY", "")
        openai_key = (self.openai_key or "").strip() or os.environ.get("OPENAI_API_KEY", "")
        self._resolved_openai_key = openai_key  # グラフの AI清書で使う

        if self.provider == PROVIDER_NANOBANANA and not gemini_key:
            raise RuntimeError("nanobanana を使うには GEMINI_API_KEY が必要です。")
        if self.provider == PROVIDER_GPT_IMAGE and not openai_key:
            raise RuntimeError("gpt-image を使うには OPENAI_API_KEY が必要です。")
        if PROVIDER_NANOBANANA in self.type_providers.values() and not gemini_key:
            raise RuntimeError("タイプ別生成で nanobanana を使うには GEMINI_API_KEY が必要です。")
        if PROVIDER_GPT_IMAGE in self.type_providers.values() and not openai_key:
            raise RuntimeError("タイプ別生成で gpt-image を使うには OPENAI_API_KEY が必要です。")

        # Phase 0
        self._progress(0, "原稿を保存中...", 1)
        manuscript_path = self.output_dir / "manuscript.txt"
        if self.resume and manuscript_path.exists():
            self._log("setup", "保存済みの原稿を保持して再開します")
        else:
            manuscript_path.write_text(self.manuscript_text, encoding="utf-8")
            self._log("setup", f"原稿を保存しました（{len(self.manuscript_text)}文字）")

        # ===== Phase 1: 分解 =====
        self._progress(1, "原稿を章/ブロック/センテンスに分解中...", 5)
        self._log("splitter", "Claude で原稿を分解しています...")
        # .docx の見出しから作った章構造があれば使う
        prebuilt = None
        pc_path = self.output_dir / "prebuilt_chapters.json"
        if pc_path.exists():
            try:
                prebuilt = load_json(pc_path, {}).get("chapters") or None
            except Exception:
                prebuilt = None
        split_result = None
        finished = {}  # 再開時: 前回できあがった行（№ → 記録）
        if self.resume:
            cached_split = load_json(self.output_dir / "split_result.json", None)
            if isinstance(cached_split, dict) and cached_split.get("rows"):
                split_result = cached_split
                finished = self._finished_rows()
                self._log("resume",
                          f"再開: 前回の分解結果を再利用（{len(split_result['rows'])} 文・Claude呼び出しスキップ）")
        if split_result is None:
            split_result = split_manuscript(client, self.manuscript_text, log=self._log,
                                            prebuilt_chapters=prebuilt)
        analysis = split_result["analysis"]
        chapters = split_result["chapters"]
        rows = split_result["rows"]
        total_sentences = split_result["total_sentences"]
        # v3 Step7: final.json の tentative_title があれば最優先（無ければ分解で推定）
        title = self.title_override or analysis.get("title", "無題")
        self._video_title = title  # グラフの実データ調査で動画の題を渡す
        try:
            self.title_callback(title)
        except Exception:
            pass

        # 上限を超える場合は、v2 は全文均等配置、v3(beat_mode) は重要度配分で間引く。
        if total_sentences > self.max_diagrams:
            self._log("warn",
                      f"センテンス {total_sentences} 個が上限 {self.max_diagrams} を超過。全文から均等/重要度配分で {self.max_diagrams} 件を画像化します。",
                      "先頭だけで打ち切らず、全文に画像が散るように配置します")

        self._log("splitter", f"分解完了: {title}", f"章 {len(chapters)} / センテンス {total_sentences}")
        save_json(self.output_dir / "split_result.json", split_result)

        with self._rows_lock:
            for r in rows:
                self._rows_state[r["no"]] = {
                    **r,
                    "status": "pending",
                    "filename": None,
                    "prompt": "",
                    "allowed_terms": [],
                    "type": "",
                    "route": "",
                    "route_reason": "",
                    "web_source_url": "",
                    "web_thumb_url": "",
                    "web_topic": "",
                    **finished.get(r["no"], {}),
                }
        # 止まっている間に人が直した・選んだ場面。種類も画像も、人が決めたまま使う（№ → 記録）
        by_hand = {no: dict(row) for no, row in finished.items() if row.get("hand_fixed")}
        if by_hand:
            self._log("resume", f"再開: 人が直した {len(by_hand)} 場面は、そのまま使います")
        self._dump_snapshot()
        self._progress(1, f"分解完了: {total_sentences} センテンス検出", 15)
        self._stop_point()

        # ===== Phase 2-router: 各文のソースを判定 =====
        # 再開時: 前回保存した routes.json（boost 等の後処理適用済み）を再利用する。
        # JSON 経由でキーが文字列化されているため int に正規化。全文をカバーして
        # いなければ（途中保存など）安全側に倒して作り直す。
        routes = None
        if self.resume:
            cached_routes = load_json(self.output_dir / "routes.json", None)
            if isinstance(cached_routes, dict) and cached_routes:
                try:
                    normalized = {int(k): v for k, v in cached_routes.items()}
                except (TypeError, ValueError):
                    normalized = None
                if normalized and all(r["no"] in normalized for r in rows):
                    routes = normalized
                    self._log("resume",
                              f"再開: ルート判定を再利用（{len(routes)} 件・Claude呼び出しスキップ）")
        if routes is None:
            if self.route_mode == "auto":
                self._progress(2, "各文のソースを判定中（ルーター）...", 16)
                self._log("router", "ルーターが各文の最適なソースを判定します")
                few_shot = self._load_route_feedback()
                if few_shot:
                    self._log("router", f"過去のルート違いフィードバック {len(few_shot)} 件を学習に反映します")
                route_instructions = self.user_instructions
                if not self.auto_web_photos:
                    route_instructions = ("Web写真は使いません。web_photoを選ばず、実在の人物や出来事は"
                                          "図解やイラストで説明してください。\n" + (route_instructions or ""))
                route_stats = {}
                routes = route_all_sentences(
                    client, rows, title,
                    user_instructions=route_instructions,
                    max_workers=self.router_concurrency, log=self._log,
                    few_shot=few_shot, stats=route_stats,
                )
                self._stop_if_ai_is_silent("文ごとの素材の選び分け", route_stats.get("unanswered", 0), len(rows))
            else:  # all_ai: v1 互換（全文 AI 生成）
                self._log("router", "route_mode=all_ai: 全文を AI 生成に回します")
                routes = {
                    r["no"]: {"route": "illustration", "reason": "all_ai モード", "search_query": "", "topic": "", "propaganda": False}
                    for r in rows
                }
            # route の後処理（boost 等）は新規計算時のみ。routes.json は処理済みを
            # 保存しているので、再利用時に再適用すると二重適用になる。
            self._apply_intro_visual_boost(rows, routes)
            self._disable_map_routes(rows, routes)
            self._limit_map_routes(rows, routes)
            self._boost_realistic_routes(rows, routes)

            if not self.allow_charts:
                converted = 0
                for rt in routes.values():
                    if rt.get("route") == "chart":
                        rt["route"] = "diagram"
                        rt["reason"] = "チャンネル設定でグラフなし"
                        converted += 1
                if converted:
                    self._log("router", f"グラフなし設定: chart {converted} 件を diagram に変換")
            self._apply_realphoto_policy(routes)

        self._apply_web_photo_policy(routes)
        save_json(self.output_dir / "routes.json", routes)
        self._stop_point()

        for r in rows:
            rt = routes.get(r["no"], {})
            r["route"] = rt.get("route", "illustration")
            r["route_reason"] = rt.get("reason", "")
        for no, rt in routes.items():
            if no not in by_hand:
                self._update_row(no, route=rt.get("route", "illustration"), route_reason=rt.get("reason", ""))

        # ===== v3 Step4: ビート確定・タイムコード・重要度加重配分（LLM不使用）=====
        # beat_mode=True のとき max_diagrams をビート単位で重要度加重配分し、画像を付ける
        # 文(display=image)だけを画像化する。False は v2（均等間引き）。失敗時は v2 に倒す。
        try:
            from allocator import allocate, write_allocation
            alloc = allocate(rows, routes, self.max_diagrams,
                             chars_per_sec=self.chars_per_sec, beat_mode=self.beat_mode)
            every_scene = self._draws_every_scene()
            filled = self._fill_scenes(rows, routes, alloc) if every_scene else 0
            for r in rows:
                a = alloc.get(r["no"], {})
                r["beat_id"] = a.get("beat_id")
                r["est_start"] = a.get("est_start", "")
                r["display"] = a.get("display", "none")
                r["importance"] = a.get("importance", 3)
                self._update_row(r["no"], beat_id=r["beat_id"],
                                 est_start=r["est_start"], importance=r["importance"],
                                 display=r["display"])
            write_allocation(self.output_dir / "allocation.json", rows, routes, alloc, every_scene=every_scene)
            if self.beat_mode:
                n_img = sum(1 for r in rows if r.get("display") == "image")
                n_hold = sum(1 for r in rows if r.get("display") == "hold")
                self._log("allocator",
                          f"ビート配分: 画像 {n_img} 枚 / 継続(hold) {n_hold} 文"
                          f"（重要度加重・上限 {self.max_diagrams}{f'・うち {filled} 枚は、前の絵を続ける場面にも付けた分' if filled else ''}）")
                for r in rows:
                    if r.get("display") in ("hold", "none") and r["no"] not in finished:
                        self._update_row(r["no"], status=r["display"])
                self._force_high_coverage_images(rows, routes)
        except Exception as e:
            self._log("error", f"allocator をスキップ（{str(e)[:80]}）。v2 配分にフォールバック。")
            self.beat_mode = False

        # 人が種類を変えた場面は、その種類で続ける。枚数の配分は元の種類で決めた後なので、ほかの場面は動かない
        drawn_at_first = {no for no in by_hand if routes.get(no, {}).get("route") in AI_ROUTES}
        for r in rows:
            mine = by_hand.get(r["no"])
            if mine:
                kind = {k: mine.get(k) or default for k, default in (("route", "illustration"), ("route_reason", ""), ("engine", "ai"))}
                r.update(kind)
                routes[r["no"]] = {**routes.get(r["no"], {}), "route": kind["route"], "reason": kind["route_reason"]}
                self._update_row(r["no"], status=mine["status"], **kind)

        # ===== v3 Step1: chart を matplotlib で決定論レンダリング（engine:render）=====
        # chart_engine=render のとき chart 文の数値を抽出し正確に描画。抽出不能/描画失敗は
        # diagram(engine:ai) へ降格して v2 同様 AI 生成へ。何が起きても v2 にフォールバック。
        for r in rows:
            r.setdefault("engine", "ai")
        if self.chart_engine == "render":
            try:
                from router import extract_chart_specs
                chart_rows = [r for r in rows if r.get("route") == "chart" and self._wants_image(r)]
                # 再開時: 前回描画済みのグラフはスキップ（抽出・描画とも不要）
                if self.resume and chart_rows:
                    chart_rows = self._keep_drawing_by_ai(chart_rows, by_hand)
                    chart_rows, drawn = self._reuse_rendered(chart_rows, finished, "diagram")
                    if drawn:
                        self._log("resume", f"再開: 描画済みグラフ {len(drawn)} 枚を再利用")
                    if self.chart_ai_restyle:
                        # 番組の絵柄への描き直しの途中で止まったグラフは、続きから（1回の上限は前回の分も数える）
                        plain = [r for r in drawn if r.get("chart_spec") and not finished[r["no"]].get("chart_variants")]
                        if plain:
                            self._restyle_charts(plain, already=len(drawn) - len(plain))
                if chart_rows:
                    self._progress(2, "chart の数値を抽出して図を描画中...", 20)
                    specs = extract_chart_specs(client, chart_rows, log=self._log,
                                                extra_context=self.fact_context)
                    to_render = []
                    for r in chart_rows:
                        spec = specs.get(r["no"])
                        if spec:
                            r["engine"] = "render"
                            r["chart_spec"] = spec
                            to_render.append(r)
                        else:
                            r["route"] = "diagram"  # 降格（chart→diagram, engine:ai）
                            r["engine"] = "ai"
                            self._update_row(r["no"], route="diagram")
                    if to_render and self.chart_research and self.chart_research_max:
                        self._research_charts(to_render)
                    if scene_plan.enabled(self.style_lock_text):
                        to_render = self._plan_number_cards(to_render)
                    if to_render:
                        self._render_charts(to_render)
            except Exception as e:
                self._log("error", f"chartレンダリングをスキップ（{str(e)[:80]}）。AI生成に回します。")
                for r in rows:
                    if r.get("route") == "chart" and r.get("engine") == "render":
                        r["engine"] = "ai"
        # ----- map（Step2）: route=map を Natural Earth GeoJSON で正確描画。降格先は illustration -----
        if self.allow_maps and self.map_engine == "render":
            try:
                from router import extract_map_specs
                map_rows = [r for r in rows if r.get("route") == "map" and self._wants_image(r)]
                # 再開時: 前回描画済みの地図はスキップ
                if self.resume and map_rows:
                    map_rows, drawn = self._reuse_rendered(map_rows, finished, "illustration")
                    if drawn:
                        self._log("resume", f"再開: 描画済み地図 {len(drawn)} 枚を再利用")
                if map_rows:
                    self._progress(2, "地図データを抽出して描画中...", 21)
                    specs = extract_map_specs(client, map_rows, log=self._log)
                    to_render = []
                    for r in map_rows:
                        spec = specs.get(r["no"])
                        if spec:
                            r["engine"] = "render"
                            r["map_spec"] = spec
                            to_render.append(r)
                        else:
                            r["route"] = "illustration"  # 降格（map→illustration, engine:ai）
                            r["engine"] = "ai"
                            self._update_row(r["no"], route="illustration")
                    if to_render:
                        self._render_maps(to_render)
            except Exception as e:
                self._log("error", f"地図レンダリングをスキップ（{str(e)[:80]}）。AI生成に回します。")
                for r in rows:
                    if r.get("route") == "map" and r.get("engine") == "render":
                        r["engine"] = "ai"
        # 前回、コードで描いた図（scene_plan の board）。再開しても、画像AIの絵として見直したり描き直したりしない
        coded = {no for no, r in finished.items() if r.get("engine") == "render" and scene_plan.board_of(r)}
        for r in rows:
            self._update_row(r["no"], engine="render" if r["no"] in coded else r.get("engine", "ai"))

        # メモリ解放: 地図用 GeoJSON（shapely 幾何・数十MB）を生成フェーズ前に手放す。
        # 画像生成が最もメモリを使うため、ここで返すと 512MB 環境の OOM を緩和できる。
        try:
            import gc
            from renderer import clear_geo_cache
            clear_geo_cache()
            gc.collect()
        except Exception:
            pass
        self._stop_point()

        # route で分類（engine:render はレンダリング済みなので AI 対象から除外）
        web_photo_rows = [r for r in rows if r.get("route") == "web_photo"]
        ai_rows = [r for r in rows if r.get("route") in AI_ROUTES
                   and r.get("engine") != "render" and self._wants_image(r)]
        skip_rows = [r for r in rows if r.get("route") == "skip"]

        # skip 文をマーク
        for r in skip_rows:
            self._update_row(r["no"], status="skipped")

        rendered_rows = [r for r in rows if r.get("engine") == "render" and self._wants_image(r)]
        hold_rows = [r for r in rows if r.get("display") == "hold"]
        no_image_rows = [r for r in rows if r.get("display") == "none"]
        self._log(
            "router",
            f"振り分け: AI生成 {len(ai_rows)} / render済み {len(rendered_rows)} / Web写真 {len(web_photo_rows)} / skip {len(skip_rows)}",
            f"hold {len(hold_rows)} / none {len(no_image_rows)} / beat_mode={self.beat_mode}"
        )

        # ===== Phase 2a: 英文プロンプト（AI 行のみ） =====
        self._progress(2, f"英文プロンプトを並列生成中（style={self.style_preset}）...", 22)
        self._log("prompter", f"{len(ai_rows)} 件（AI生成対象）のプロンプトを生成します")
        ai_rows_for_prompts = self._attach_diagram_context(ai_rows, rows)
        # 再開時: 前回のプロンプトが今回の対象を全てカバーしていれば再利用（Claude節約）。
        # 対象が変わっていたら（ルート再計算等）安全側に倒して作り直す。
        rows_with_prompts = None

        def make_prompts(targets):
            prompt_stats = {}
            made = generate_all_prompts(
                client, targets, title=title,
                user_instructions=self.user_instructions,
                style_preset=self.style_preset, worldview_desc=self.worldview_desc,
                max_workers=6, log=self._log, style_lock=self.style_lock, stats=prompt_stats, script=rows,
            )
            self._stop_if_ai_is_silent("画像の指示文づくり", prompt_stats.get("unanswered", 0), len(targets))
            self._remove_image_text_terms(made)
            return made

        if self.resume:
            cached_prompts = (load_json(self.output_dir / "prompts.json", {}) or {}).get("rows")
            if cached_prompts:
                need = {r["no"] for r in ai_rows_for_prompts}
                have = {r.get("no") for r in cached_prompts if r.get("prompt")}
                # 人が写真・グラフ・画像なしに変えた場面は外す（入れたままだと、前の絵に戻る）。人が AI の絵に変えた場面は、
                # 絵ができているので指示文が無くてもよい（足りないとみると、ほかの場面の指示文まで全部作り直す）
                cached_prompts = ([r for r in cached_prompts if r.get("no") not in by_hand or (r.get("no") in need and r.get("prompt"))]
                                  + [{**r, **{k: by_hand[r["no"]][k] for k in ("prompt", "allowed_terms", "diagram_blueprint", "type", "character",
                                                                               "suasi_pose", "suasi_pose_reason") if by_hand[r["no"]].get(k)}}
                                     for r in ai_rows_for_prompts if r["no"] in by_hand and r["no"] not in have])
                have |= set(by_hand)
                if need and need.issubset(have):
                    rows_with_prompts = cached_prompts
                    self._log("resume",
                              f"再開: 画像プロンプトを再利用（{len(rows_with_prompts)} 件・Claude呼び出しスキップ）")
                    # 前回 AI の答えが無くて簡易の指示文になった文は、まだ絵が無ければ頼み直す
                    simple = {r.get("no") for r in cached_prompts if r.get("prompt_fallback")} - set(finished)
                    targets = [r for r in ai_rows_for_prompts if r["no"] in simple]
                    if targets:
                        self._log("resume", f"簡易の指示文だった {len(targets)} 件を、AI に頼み直します")
                        renewed = {r["no"]: r for r in make_prompts(targets)}
                        rows_with_prompts = [renewed.get(r.get("no"), r) for r in cached_prompts]
        if rows_with_prompts is None:
            rows_with_prompts = make_prompts(ai_rows_for_prompts)
        save_json(self.output_dir / "prompts.json", {"rows": rows_with_prompts})
        self._log("prompter", f"プロンプト生成完了: {len(rows_with_prompts)} 件")

        for r in rows_with_prompts:
            self._update_row(
                r["no"],
                prompt=r.get("prompt", ""),
                allowed_terms=r.get("allowed_terms", []),
                diagram_blueprint=r.get("diagram_blueprint", {}),
                suasi_pose=r.get("suasi_pose", ""),
                suasi_pose_reason=r.get("suasi_pose_reason", ""),
                type=r.get("type", "illustration"),
                prompt_fallback=bool(r.get("prompt_fallback")),
                # 描く前の設計で図解と場面の絵を選び直した時は、画面と作り直しの種類もそろえる
                **({"route": r["type"]} if scene_plan.is_planned(r) and r["no"] not in by_hand else {}),
            )
        self._progress(2, "プロンプト生成完了", 35)
        self._stop_point()

        # ===== Phase 2b: Web 画像 URL 取得（並列実行） =====
        # 部分結果を保持する list（タイムアウト時にも参照できる）
        web_results_accumulator: list = []
        web_image_use_counts: dict = {}
        web_image_use_lock = threading.Lock()
        # 写真を使うかは photo_gate の中で決める。待つのをやめた後（photos_over）に見つかった写真は使わない。
        # 使うと、代わりに描いた絵や、完成した後に人が直した記録が、後から写真とその出典に置き換わる（2026-12-24）
        photo_gate, photos_over = self._photo_gate, threading.Event()
        incoming = self.output_dir / "web_incoming"  # images/ の中に置くと、使わなかった写真も ZIP に入る

        def _photos_closed():
            return self._closed or photos_over.is_set()

        def _web_on_item(info, replay=False):
            """写真が1枚見つかった時。replay は、再開した時に前回の結果を当て直す時。"""
            if _photos_closed() or info["no"] in by_hand:
                return
            dedupe_key = self._web_image_dedupe_key(info)
            if dedupe_key:
                with web_image_use_lock:
                    used = web_image_use_counts.get(dedupe_key, 0)
                    if used >= self.max_web_image_reuse:
                        self._log(
                            "websearch",
                            f"重複Web写真をスキップ: no={info.get('no')} / 既に {used} 回使用",
                            (info.get("source_title") or info.get("source_url") or "")[:120],
                        )
                        with photo_gate:
                            if _photos_closed():
                                return
                            self._update_row(
                                info["no"],
                                web_source_url=info.get("source_url", ""),
                                web_thumb_url=info.get("thumb_url", ""),
                                web_topic=info.get("topic", ""),
                                web_source_title=info.get("source_title", ""),
                                web_source_type=info.get("source_type", ""),
                                web_duplicate_skipped=True,
                                error=f"同じWeb写真が上限{self.max_web_image_reuse}回に達したためAI代替へ回します",
                            )
                        return
                    web_image_use_counts[dedupe_key] = used + 1

            # サムネをローカルに DL して実画像として表示・ZIP 同梱できるようにする
            from web_searcher import download_thumbnail
            fname = f"{info['no']}.jpg"  # 数字だけのファイル名（№と一致）
            thumb_url = info.get("thumb_url", "")
            # 前回落とした写真は、前回の結果を当て直す時だけ使う（新しく見つけた写真に当てると、写真と出典がずれる）
            saved = replay and bool(thumb_url) and self._existing_image(info["no"], fname) == fname
            waiting = None
            if thumb_url and not saved:
                incoming.mkdir(parents=True, exist_ok=True)
                waiting = incoming / fname
                if not download_thumbnail(thumb_url, waiting):
                    waiting = None
            try:
                with photo_gate:
                    if _photos_closed():
                        return
                    if waiting and waiting.is_file():
                        os.replace(waiting, self.images_dir / fname)
                        saved = True
                    web_results_accumulator.append(info)
                    _web_record(info, fname if saved else "")
            finally:
                if waiting:
                    waiting.unlink(missing_ok=True)

        def _web_record(info, local_file):
            """見つかった写真を記録する（photo_gate の中で呼ぶ）。"""
            update = dict(
                web_source_url=info.get("source_url", ""),
                web_thumb_url=info.get("thumb_url", ""),
                web_local_file=local_file,
                web_topic=info.get("topic", ""),
                web_source_title=info.get("source_title", ""),
                web_source_type=info.get("source_type", ""),
                # v3 Step3: Commons のライセンス・クレジット（CSV / credits.txt 用）
                license=info.get("license", ""),
                attribution=info.get("attribution", ""),
                commons_page_url=info.get("commons_page_url", ""),
                web_note=info.get("photo_note", ""),  # 写っているもの（別の店舗・今の姿なら ※ の注記）
                web_material_type=info.get("material_type", ""),  # 資料パックの分類用
                # 差し替え候補（検索でヒットした他ページ）。UIの「候補から選ぶ」で使う
                web_candidates=[
                    {"url": u.get("url", ""), "title": u.get("title", "")}
                    for u in (info.get("all_urls") or [])[:4] if u.get("url")
                ],
            )
            if local_file:
                # Web写真も「画像1枚」として扱う。これを入れないと画面上は画像が見えても
                # 件数カウントでは pending のままになり、「50枚中8枚」のように見える。
                update.update(status="ok", error="")
                # AI の絵が先にできている場面（一次情報を広く集めるチャンネル）は、絵を写真に替えず、写真は参考として添える
                update["filename"] = self._rows_state.get(info["no"], {}).get("filename") or local_file
            self._update_row(info["no"], **update)
            try:
                save_json(
                    self.output_dir / "web_results.json",
                    {"items": list(web_results_accumulator)},
                )
            except Exception:
                pass

        def _web_save_final():
            with photo_gate:
                if self._closed:
                    return
                try:
                    save_json(
                        self.output_dir / "web_results.json",
                        {"items": list(web_results_accumulator)},
                    )
                    # v3 Step3: 採用した Commons 画像のクレジット一覧（概要欄用）
                    from commons_searcher import build_credits_text
                    txt = build_credits_text(list(web_results_accumulator))
                    (self.output_dir / "credits.txt").write_text(txt, encoding="utf-8")
                except Exception:
                    pass

        def _web_search_done():
            if not photos_over.is_set():  # 待つのをやめた後は、待っていた側が書き終えている
                _web_save_final()

        def _stop_looking():
            return photos_over.is_set() or self._stopped()

        web_thread = None

        # 再開時: 前回の Web/Commons 取得結果を再生してから、未取得分だけ検索する
        resumed_web_nos = set()
        # 写真が見つからず AI が代わりに描いた文。もう探さない（見つかると、AI の絵が「Web写真」の名札になる）
        drawn_for_web = {no for no, row in finished.items() if row.get("web_fallback")}
        if self.resume:
            cached_web = (load_json(self.output_dir / "web_results.json", {}) or {}).get("items") or []
            for info in cached_web:
                no = info.get("no")
                if no is None or no in resumed_web_nos:
                    continue
                if no in by_hand:
                    continue  # 人が別の写真・絵に替えた。使わなくなった写真の出典を残さない
                resumed_web_nos.add(no)
                if no in drawn_for_web:
                    web_results_accumulator.append(info)
                    continue
                try:
                    _web_on_item(info, replay=True)
                except Exception:
                    continue
            for no, row in by_hand.items():
                if shows_photo(row) and row.get("web_source_url"):  # 人が選んだ写真の出典も、クレジットの一覧に入れる
                    web_results_accumulator.append(dict(
                        no=no, source_url=row["web_source_url"], source_title=row.get("web_source_title", ""),
                        thumb_url=row.get("web_thumb_url", ""), topic=row.get("web_topic", ""), source_type=row.get("web_source_type", ""),
                        license=row.get("license", ""), attribution=row.get("attribution", ""),
                        commons_page_url=row.get("commons_page_url", "")))
            if resumed_web_nos:
                self._log("resume", f"再開: Web/Commons 画像 {len(resumed_web_nos)} 件を再利用（検索スキップ）")
                _web_save_final()

        if self.auto_web_photos and self.route_mode == "auto" and (web_photo_rows or self.web_search_profile == "primary_media"):
            # 通常はルーターが web_photo に振った文だけ検索。
            # primary_media（成功の法則）は、記事・一次資料・講演ページも拾うため、
            # web_photo 以外の重要文も追加選定して最大 web_image_count 件まで検索する。
            selections = []
            if self.web_search_profile == "primary_media":
                material_rows = [
                    r for r in rows
                    if r.get("route") != "skip" and r.get("display") in ("image", "hold", None, "")
                ]
                target_count = min(max(self.web_image_count, len(web_photo_rows)), 120)
                self._log(
                    "websearch",
                    f"一次情報/記事/講演ページの素材検索を拡張: 目標 {target_count} 件（候補 {len(material_rows)}）"
                )
                from web_searcher import select_search_worthy_sentences
                selections = select_search_worthy_sentences(
                    client, material_rows, target_count=target_count,
                    log=self._log, profile=self.web_search_profile,
                )
            else:
                for r in web_photo_rows:
                    if not self._wants_image(r):
                        continue
                    rt = routes.get(r["no"], {})
                    selections.append({
                        "no": r["no"],
                        "query": rt.get("search_query") or r.get("sentence", "")[:30],
                        "topic": rt.get("topic") or r.get("sentence", "")[:20],
                        "sentence": r.get("sentence", ""),  # 写真に写っているものの確認用
                        **({"scene": r.get("block_text", "")} if rt.get("ai_photo") else {}),
                    })
                    # 1枚の「Web写真で作り直す」でも同じ検索語を使えるよう行に残す（9/28）
                    self._update_row(r["no"], web_query=selections[-1]["query"],
                                     web_query_topic=selections[-1]["topic"])
            # 再開時: 前回取得済みの文・人が直した文は検索対象から外す
            if resumed_web_nos or drawn_for_web or by_hand:
                selections = [s for s in selections if s.get("no") not in resumed_web_nos | drawn_for_web | set(by_hand)]
            web_workers = 8 if self.web_search_profile == "primary_media" else 4
            self._log("websearch",
                      f"Web 画像取得を並列起動: {len(selections)} 件（ルーター選定・同時 {web_workers} 並列）")

            def name_scenes():
                """実写風が合う場面は、選び分けの時に検索語が付かない。文と前後の段落から、探す物を決める。"""
                from concurrent.futures import ThreadPoolExecutor
                from commons_searcher import suggest_query
                scenes = [s for s in selections if "scene" in s]
                with ThreadPoolExecutor(max_workers=web_workers) as pool:
                    found = pool.map(lambda s: {} if _stop_looking() else suggest_query(client, s["sentence"], s["scene"], True), scenes)
                    for s, words in zip(scenes, found):
                        with photo_gate:
                            if words and not _photos_closed():
                                s.update(query=words["query"], topic=words["topic"] or s["topic"])
                                self._update_row(s["no"], web_query=s["query"], web_query_topic=s["topic"])

            def web_task_auto():
                try:
                    name_scenes()
                    if self.photo_source in ("commons", "commons_then_quote"):
                        # v3 Step3: Wikimedia Commons 限定（許可ライセンスのみ・権利安全）
                        from commons_searcher import run_commons_search_for_selections
                        found = run_commons_search_for_selections(
                            client, selections, max_workers=web_workers,
                            log=self._log, item_callback=_web_on_item, should_stop=_stop_looking,
                            used=[found["source_url"] for found in web_results_accumulator if found.get("source_url")],
                        )
                        if self.photo_source == "commons_then_quote" and not _stop_looking():
                            # 2026-09-28 社長「引用で使う前提で範囲を広げたら編集しやすくなりそう」:
                            # Commons に無かった文は、公式サイト・百科事典・報道の写真を引用として探す
                            from quote_searcher import run_quote_search_for_selections
                            # 特定の物でなくてよい場面（scene）は、自由に使える Commons だけ。引用で他社の写真を借りない
                            run_quote_search_for_selections(
                                client, [s for s in selections if s["no"] not in found and "scene" not in s],
                                max_workers=3, log=self._log, item_callback=_web_on_item,
                                should_stop=_stop_looking,
                            )
                    else:
                        run_web_search_for_selections(
                            client, selections, max_workers=web_workers,
                            log=self._log, item_callback=_web_on_item,
                            profile=self.web_search_profile, should_stop=_stop_looking,
                        )
                except Exception as e:
                    self._log("error", f"Web/Commons 画像取得失敗: {str(e)[:120]}")
                _web_search_done()

            web_thread = threading.Thread(target=web_task_auto, daemon=True)

        elif self.auto_web_photos and self.route_mode == "all_ai" and self.web_image_count > 0:
            # v1 互換: web_image_count で内部選定
            self._log("websearch",
                      f"Web 画像取得を並列起動: 目標 {self.web_image_count} 件（v1 選定・同時 8 並列）")

            def web_task_v1():
                try:
                    run_web_search(
                        client, rows_with_prompts,
                        target_count=self.web_image_count, max_workers=8,
                        log=self._log, item_callback=_web_on_item,
                        profile=self.web_search_profile, should_stop=_stop_looking,
                    )
                except Exception as e:
                    self._log("error", f"Web 画像取得失敗: {str(e)[:120]}")
                _web_search_done()

            web_thread = threading.Thread(target=web_task_v1, daemon=True)

        if web_thread:
            web_thread.start()

        # ===== 制作資料パック: 元ネタ動画の収集（画像生成と並行・ベストエフォート） =====
        # 章ごとに「内容の元ネタになり得る実在の動画」（講演/インタビュー/公式ch等）を
        # Web検索で収集し、完成時に sources.html/md へまとめる（裏取り・演出参考用。動画内素材には使わない）。
        source_videos: dict = {}
        source_videos_done = threading.Event()
        if self.build_source_pack:
            cached_videos = load_json(self.output_dir / "source_videos.json", None) if self.resume else None
            if isinstance(cached_videos, dict) and cached_videos:
                source_videos.update({int(k): v for k, v in cached_videos.items() if str(k).isdigit()})
                source_videos_done.set()
                self._log("resume", f"再開: 元ネタ動画 {sum(len(v) for v in source_videos.values())} 本を再利用")
            else:
                def _collect_videos():
                    try:
                        from source_collector import collect_source_videos
                        got = collect_source_videos(
                            client, title, chapters, rows,
                            per_chapter=self.source_videos_per_chapter, log=self._log,
                            routes=routes)
                        source_videos.update(got)
                        save_json(self.output_dir / "source_videos.json", source_videos)
                    except Exception as e:
                        self._log("sources", f"元ネタ動画の収集をスキップ（{str(e)[:80]}）")
                    finally:
                        source_videos_done.set()
                self._log("sources", "元ネタ動画（講演/インタビュー/公式ch等）を並行収集します")
                threading.Thread(target=_collect_videos, daemon=True).start()
        else:
            source_videos_done.set()

        # ===== Phase 3: 画像生成（全文均等配置で選定） =====
        # Step A: skip_decorative なら decorative 行を先に除外（候補から外す）
        candidates = []
        skipped_decorative = 0
        for r in rows_with_prompts:
            if self.skip_decorative and r.get("type") == "decorative":
                self._update_row(r["no"], status="skipped")
                skipped_decorative += 1
                continue
            candidates.append(r)

        # Step B: 選定。beat_mode は allocator が配分済み（candidates 全部）。
        # v2 は候補が max_diagrams 超なら均等間引き。
        if self.beat_mode:
            selected_nos = set(r["no"] for r in candidates)
        else:
            # 人が直した場面は間引かない。ほかの場面の選び方が前回と変わらないよう、初めの種類のまま数える
            pool = [r for r in candidates if r["no"] not in by_hand] + [r for r in rows if r["no"] in drawn_at_first]
            selected_nos = self._select_evenly_distributed(sorted(pool, key=lambda r: r["no"]), self.max_diagrams) | set(by_hand)
        self._log("generator",
                  f"画像配置方式: 全文均等配置 "
                  f"(候補 {len(candidates)} / 選定 {len(selected_nos)} / 上限 {self.max_diagrams})")

        # Step C: 各 row のステータスを「選定済み（pending）」or「間引き」にマーク
        generation_targets = []
        resumed_targets = []  # 再開で使い回した画像。作らないが、見直しは新しい画像と同じに行う
        resumed_boards = []   # 再開で使い回した、コードで描いた図
        thinned_count = 0
        for r in rows_with_prompts:
            no = r["no"]
            if self.skip_decorative and r.get("type") == "decorative":
                continue  # 既に skipped
            if no in selected_nos:
                # 画像 type はルーターの route を最優先（realphoto/map 等を確実に反映）
                route_type = r.get("type") if scene_plan.is_planned(r) else routes.get(no, {}).get("route", "")
                img_type = route_type if route_type in AI_ROUTES else r.get("type", "illustration")
                target = {
                    "index": no,
                    "prompt": r.get("prompt", ""),
                    "type": img_type,
                    "section": r.get("chapter_title", ""),
                    "chapter_index": r.get("chapter_index"),
                    "block_index": r.get("block_index"),
                    "excerpt": r.get("sentence", ""),
                    "block_text": r.get("block_text", ""),  # 検証の文脈用（前後段落）
                    "keypoint": r.get("sentence", "")[:30],
                    "allowed_terms": r.get("allowed_terms", []),
                    "diagram_blueprint": r.get("diagram_blueprint", {}),
                    "suasi_pose": r.get("suasi_pose", ""),
                    "suasi_pose_reason": r.get("suasi_pose_reason", ""),
                    "style": self.style_preset,
                    # キャラ固定: 先生が描かれる illustration のみ参照画像を使う
                    "character": bool(r.get("character", False)) and img_type == "illustration",
                }
                # 再開時: 前回生成済みの画像はそのまま採用（API呼び出しゼロ）
                fn = self._existing_image(no, finished.get(no, {}).get("filename")) if self.resume else ""
                if fn:
                    self._update_row(no, status="ok", filename=fn)
                    (resumed_boards if no in coded and scene_plan.board_of(target) else resumed_targets).append((target, fn))
                else:
                    generation_targets.append(target)
            else:
                # 候補だったが均等配置から外れた → 「間引き」
                self._update_row(no, status="thinned")
                thinned_count += 1

        # 図の設計（board）がある場面は、画像AIに頼まず、コードが正確な文字で描く（画像代はかからない）
        boards = self._draw_boards(generation_targets)
        if boards:
            drawn_by_code = {t["index"] for t, _ in boards}
            generation_targets = [t for t in generation_targets if t["index"] not in drawn_by_code]
        boards += resumed_boards

        resumed_ai_done = len(resumed_targets)
        if resumed_ai_done:
            self._log("resume",
                      f"再開: 生成済みAI画像 {resumed_ai_done} 枚を再利用（残り {len(generation_targets)} 枚のみ生成）")

        # ===== v3 Step6: エンティティ参照（一貫性ロック）=====
        # 同じ被写体（国・組織・繰り返す概念）が 3 回以上 AI 画像に登場するとき、
        # 初出を canonical とし、後続は canonical 画像を参照に見た目を揃える。
        # beat_mode（v3 チャンネル）のときのみ。失敗しても生成は止めない。
        if self.beat_mode and generation_targets:
            try:
                from allocator import assign_entity_refs
                image_nos = [t["index"] for t in generation_targets]
                ent_assign = assign_entity_refs(image_nos, routes)
                if ent_assign:
                    targets_by_no = {t["index"]: t for t in generation_targets}
                    for no, a in ent_assign.items():
                        t = targets_by_no.get(no)
                        if not t:
                            continue
                        t["entity_role"] = a["role"]
                        t["entity_name"] = a["entity"]
                        if a["role"] == "follower":
                            t["entity_ref_of"] = a["canon_no"]
                    n_canon = sum(1 for v in ent_assign.values() if v["role"] == "canonical")
                    n_follow = sum(1 for v in ent_assign.values() if v["role"] == "follower")
                    n_kind = len({v["entity"] for v in ent_assign.values()})
                    self._log("generator",
                              f"エンティティ参照ロック: 初出 {n_canon} / 後続 {n_follow}（{n_kind} 種の繰り返し被写体）",
                              "後続は初出画像を参照して見た目を統一します")
            except Exception as e:
                self._log("generator", f"エンティティ参照の割当をスキップ（{str(e)[:80]}）")

        provider_label = self._provider_label(self.provider, self.openai_quality)
        _gemini_label = gemini_options_label(self.gemini_thinking_level, self.gemini_image_size)
        if _gemini_label:
            self._log("generator", f"Nano Banana の設定: {_gemini_label}")
        active_providers = {
            self._provider_for_target(t) for t in generation_targets
        } if generation_targets else {self.provider}
        if len(active_providers) > 1:
            self._log(
                "generator",
                "タイプ別モデル生成を有効化",
                " / ".join(sorted(self._provider_label(p, self.openai_quality) for p in active_providers)),
            )
        # メモリ安全: 大量枚数のジョブは並列を控えめにして OOM/API失敗を避ける。
        # （同時に処理する画像が減るとピークメモリが下がる。安定優先で少し遅くなる。）
        n_gen = len(generation_targets)
        from image_memory import effective_concurrency
        eff_concurrency = effective_concurrency(self.concurrency)
        if n_gen > 120:
            eff_concurrency = min(eff_concurrency, 3)
        elif n_gen > 60:
            eff_concurrency = min(eff_concurrency, 3)
        if eff_concurrency != self.concurrency:
            self._log("generator",
                      f"メモリ保護のため並列を {self.concurrency} → {eff_concurrency} に調整（{n_gen} 枚）",
                      "サーバーのメモリ上限に合わせ、画像の大きさ・品質を保ったまま順番に生成します")
        self._progress(3,
                       f"画像を並列生成中（{provider_label} / 同時 {eff_concurrency} 枚 / {n_gen} 枚）...",
                       40)
        self._log("generator",
                  f"{provider_label} で {n_gen} 枚を並列生成します",
                  f"スタイル: {self.style_preset}")

        generation_done_offset = 0
        current_provider_label = provider_label

        def on_item_event(info: dict):
            no = info.get("index", 0)
            status = info.get("status", "")
            update = {"status": status, "error": info.get("error") or ""}  # 遅れて描けた絵に、時間切れの文を残さない
            if status == "ok":
                update["filename"] = info.get("filename")
            self._update_row(no, **update)
            # 生成が1枚進むたびにプログレスバー(40→85%)とメッセージを更新し、
            # 長時間ジョブでも「止まって見えない」ようにする。
            if status in ("ok", "failed"):
                gt = n_gen
                done = generation_done_offset + (info.get("completed_total") or 0) + (info.get("failed_total") or 0)
                if gt:
                    pct = 40 + int(done / gt * 45)
                    self._progress(3,
                                   f"画像を並列生成中（{done}/{gt} 枚 / {current_provider_label}）...",
                                   min(85, pct))

        def draw(provider, targets, concurrency, callback):
            drawn = run_parallel_generation(
                prompts=targets,
                channel_id=self.channel_id,
                output_dir=self.images_dir,
                provider=provider,
                gemini_api_key=gemini_key,
                openai_api_key=openai_key,
                openai_quality=self.openai_quality,
                openai_model=self.openai_model, **self._gemini_options(),
                concurrency=concurrency,
                style_preset=self.style_preset,
                progress_callback=callback,
                reference_image_path=self.character_ref_path,
                style_lock_text=self.style_lock_text,
            )
            self._stop_if_no_room(drawn)
            return drawn

        generation_batches = self._chunk_generation_targets(
            generation_targets,
            self.generation_batch_size,
            mode=self.generation_batch_mode,
        )
        if len(generation_batches) > 1:
            mode_label = "章ごと" if self.generation_batch_mode == "chapter" else "章/ブロック単位"
            self._log(
                "generator",
                f"{mode_label}の分割生成: {len(generation_batches)} バッチ",
                f"mode={self.generation_batch_mode} / batch_size={self.generation_batch_size}。各バッチ完了ごとに保存します",
            )

        results = []
        for batch_idx, batch_targets in enumerate(generation_batches, start=1):
            self._stop_point()
            if len(generation_batches) > 1:
                first = batch_targets[0]
                label = first.get("section") or f"バッチ {batch_idx}"
                self._progress(
                    3,
                    f"画像生成 {batch_idx}/{len(generation_batches)}: {label}（{len(batch_targets)}枚）...",
                    min(84, 40 + int(generation_done_offset / max(1, n_gen) * 45)),
                )
                self._log(
                    "generator",
                    f"章/ブロック {batch_idx}/{len(generation_batches)} を生成中: {len(batch_targets)} 枚",
                    label,
                )

            # 生成先ごとにまとめる。以前は隣り合う絵だけをまとめていて、種類が交互に並ぶ回は1枚ずつになっていた
            provider_groups = self._group_by_provider(batch_targets)

            batch_results = []
            for target_provider, provider_targets in provider_groups:
                current_provider_label = self._provider_label(target_provider, self.openai_quality)
                if len(provider_groups) > 1 or len(active_providers) > 1:
                    type_counts = {}
                    for t in provider_targets:
                        typ = t.get("type", "illustration")
                        type_counts[typ] = type_counts.get(typ, 0) + 1
                    self._log(
                        "generator",
                        f"{current_provider_label} で生成: {len(provider_targets)} 枚",
                        " / ".join(f"{k}:{v}" for k, v in sorted(type_counts.items())),
                    )

                batch_results.extend(draw(target_provider, provider_targets, eff_concurrency, on_item_event))
                generation_done_offset += len(provider_targets)
            results.extend(batch_results)
            if len(generation_batches) > 1:
                b_success = sum(1 for r in batch_results if r.get("success"))
                b_fail = len(batch_results) - b_success
                self._save_generation_checkpoint(batch_idx, len(generation_batches), batch_targets, batch_results)
                self._log(
                    "generator",
                    f"章/ブロック {batch_idx}/{len(generation_batches)} 完了・保存: 成功 {b_success} / 失敗 {b_fail}"
                )
                try:
                    import gc
                    gc.collect()
                except Exception:
                    pass

        results = self._redo_brief_failures(results, generation_targets, draw, eff_concurrency)
        new_success = sum(1 for r in results if r.get("success"))
        fail_count = len(results) - new_success
        success_count = new_success + resumed_ai_done + len(boards)
        self._log("generator",
                  f"画像生成完了: 成功 {success_count} / 失敗 {fail_count}"
                  + (f"（うち再開で再利用 {resumed_ai_done} 枚）" if resumed_ai_done else "")
                  + (f"（うちコードで描いた図 {len(boards)} 枚）" if boards else ""))
        self._stop_point()

        # ===== Phase 3b: できた絵を全部見直す → 外れたら1回だけ描き直し、もう一度見直す =====
        # 見直しは補助の工程。何があってもジョブ完了を止めない（必ず先へ進む）。
        if self.verify_diagrams:
            # 生成フェーズのバッファを解放してから検証に入る（512MB環境のOOM対策）。
            import gc as _gc
            _gc.collect()
            theme = title
            _sum = analysis.get("summary", "")
            if _sum:
                theme = f"{title}（{_sum}）"
            # 再開で使い回した絵も含める（作り直さないので、以前は見直しの対象から外れていた）。前回の見直しが済んだ絵は除く
            reused = [(t, fn) for t, fn in resumed_targets if not self._review_settled(self._rows_state[t["index"]])]
            if len(reused) < resumed_ai_done:
                self._log("resume", f"再開: 見直しが済んだ {resumed_ai_done - len(reused)} 枚は、見直しの結果も再利用")
            review_results = results + [{"success": True, "index": t["index"], "filename": fn} for t, fn in reused]
            review_targets = generation_targets + [t for t, _ in reused]
            try:
                if self._review_boards(boards, rows_with_prompts, rows, client, title, theme):
                    save_json(self.output_dir / "prompts.json", {"rows": rows_with_prompts})
            except Exception as e:
                self._log("error", f"コードで描いた図の見直しをスキップしました（{str(e)[:80]}）。図はそのまま使えます。")
            try:
                self._verify_and_fix(review_results, review_targets, gemini_key, openai_key, theme=theme)
            except Exception as e:
                self._log("error", f"検証フェーズをスキップしました（{str(e)[:80]}）。生成画像はそのまま使えます。")
            try:
                self._flag_check_ai_images(review_results, review_targets, theme=theme,
                                           keys=(gemini_key, openai_key))
            except Exception as e:
                self._log("verify", f"軽量検品をスキップ（{str(e)[:80]}）")
            try:
                # 腕・手は、使い回した絵も渡す（見終わった絵・人が直した絵は、中で外す）
                self._check_limbs(results + [{"success": True, "index": t["index"], "filename": fn} for t, fn in resumed_targets],
                                  generation_targets + [t for t, _ in resumed_targets], keys=(gemini_key, openai_key))
            except Exception as e:
                self._log("verify", f"腕・手の検品をスキップ（{str(e)[:80]}）")
            self._stop_point()

        # Web 検索の完了を待つ。
        # 通常チャンネルで長く待ちすぎると「画像生成は終わったのに止まった」ように見える。
        # 未取得分は下の AI 代替生成で穴埋めできるため、通常は短めに切り上げる。
        # 成功の法則(primary_media)だけは記事/一次資料を大量に探すので長めに待つ。
        if web_thread:
            self._progress(3, "Web 画像取得の完了を待機中...", 92)
            wait_minutes = 12 if self.web_search_profile == "primary_media" else 5
            self._log("websearch",
                      f"Web 画像取得の完了を最大 {wait_minutes} 分待機します...")
            waited = 0
            wait_seconds = wait_minutes * 60
            while web_thread.is_alive() and waited < wait_seconds:
                self._wait_or_stop(lambda s: (web_thread.join(timeout=s), not web_thread.is_alive())[1], 30)
                waited += 30
                if web_thread.is_alive():
                    self._log(
                        "websearch",
                        f"Web 画像取得待機中: {min(waited, wait_seconds)}/{wait_seconds}秒"
                        f"（部分結果 {len(web_results_accumulator)} 件）"
                    )
            with photo_gate:
                photos_over.set()  # ここから先に見つかった写真は使わない（代わりの絵を描き始めるため）
            if web_thread.is_alive():
                self._log("warn",
                          f"Web 画像取得が {wait_minutes} 分以内に完了しませんでした。"
                          f"部分結果（{len(web_results_accumulator)} 件）で続行します。")
                _web_save_final()
            try:
                incoming.rmdir()  # 使わなかった置き場を残さない（まだ落としている途中なら残る）
            except OSError:
                pass

        # ===== Phase 3c: Web/Commons で拾えなかった画像を AI で穴埋め =====
        # ルーターが web_photo に振った行は通常 AI 生成から外れるため、Commons/Web が0件だと
        # 「待機」のまま画像枚数が大きく減る。画像化対象(display=image)なのにローカル画像が無い
        # 行だけを realphoto に降格して、AI実写風で代替生成する。
        # AI実写風なしのチャンネル（allow_ai_realphoto=False）は世界観イラストで代替する。
        # 先に写真を探すチャンネル（realphoto_after_photo）は、場面ごとにどちらかを決める。
        self._stop_point()
        web_fallback_results = []
        fallback_targets = []
        if self.route_mode == "auto" and web_photo_rows:
            stand_in = {r["no"]: self._realphoto_fallback_route(routes.get(r["no"])) for r in web_photo_rows}
            label = {"realphoto": "AI実写風", "illustration": "世界観イラスト"}

            def drawn_as(r):
                """代わりに描く絵の種類。描く前の設計が、場面の絵と図解を選び直した時は、それに合わせる。"""
                kind = stand_in[r["no"]]
                return r["type"] if kind == "illustration" and scene_plan.is_planned(r) else kind

            def plan_of(r):
                return r.get("diagram_blueprint") or {} if stand_in[r["no"]] == "illustration" else {}

            def fallback_target(r):
                kind = drawn_as(r)
                return {
                    "diagram_blueprint": plan_of(r),
                    "index": r["no"],
                    "prompt": r.get("prompt", ""),
                    "type": kind,
                    "suasi_pose": r.get("suasi_pose", ""),
                    "suasi_pose_reason": r.get("suasi_pose_reason", ""),
                    "section": r.get("chapter_title", ""),
                    "chapter_index": r.get("chapter_index"),
                    "block_index": r.get("block_index"),
                    "excerpt": r.get("sentence", ""),
                    "block_text": r.get("block_text", ""),
                    "keypoint": r.get("sentence", "")[:30],
                    "allowed_terms": r.get("allowed_terms", []),
                    "style": self.style_preset,
                    # 世界観イラストで代替する時は、先生が描かれる行だけ参照画像を使う
                    "character": bool(r.get("character", False)) and kind == "illustration",
                }

            missing_web_rows = []
            reused_fallback = []  # 再開時: 前回 AI が代わりに描いた絵
            reused_boards, fallback_boards = [], []  # 代わりに、コードで描いた図（前回の分・今回の分）
            with self._rows_lock:
                state_by_no = {no: dict(st) for no, st in self._rows_state.items()}
            for r in web_photo_rows:
                if not self._wants_image(r):
                    continue
                st = state_by_no.get(r["no"], {})
                kind = stand_in[r["no"]]
                if r["no"] in drawn_for_web:
                    by_code = r["no"] in coded
                    self._update_row(r["no"], route=drawn_as(st), engine="render" if by_code else "ai",
                                     route_reason=f"Web画像取得失敗→{label[kind]}で代替")
                    (reused_boards if by_code else reused_fallback).append(st)
                    continue
                has_local_web = bool(st.get("web_local_file"))
                has_ai_file = bool(st.get("filename"))
                if has_local_web or has_ai_file:
                    continue
                rr = dict(r)
                rr["route"] = kind
                rr["route_reason"] = f"Web画像取得失敗→{label[kind]}で代替"
                rr["engine"] = "ai"
                missing_web_rows.append(rr)

            if missing_web_rows:
                self._progress(3, f"Web未取得分をAI代替生成中（0/{len(missing_web_rows)}）...", 93)
                self._log(
                    "websearch",
                    f"Web/Commonsで取得できなかった {len(missing_web_rows)} 件を"
                    + "・".join(dict.fromkeys(label[r["route"]] for r in missing_web_rows)) + "で代替生成します",
                    "50枚指定時にWeb取得失敗分が待機のまま残る問題を防ぎます",
                )
                # 使わなかった写真の出典を、代わりに描く絵に付けない（一次情報を集めるチャンネルのページは参考として残す）
                unused = {} if self.web_search_profile == "primary_media" else NO_PHOTO
                for r in missing_web_rows:
                    self._update_row(
                        r["no"],
                        route=r["route"],
                        route_reason=r["route_reason"],
                        engine="ai",
                        status="pending",
                        web_fallback=True,
                        web_duplicate_skipped=False,
                        **unused,
                    )
                fallback_rows_for_prompts = self._attach_diagram_context(missing_web_rows, rows)
                fallback_stats = {}
                fallback_prompts = generate_all_prompts(
                    client, fallback_rows_for_prompts, title=title,
                    user_instructions=self.user_instructions,
                    style_preset=self.style_preset, worldview_desc=self.worldview_desc,
                    max_workers=4, log=self._log, style_lock=self.style_lock, stats=fallback_stats, script=rows,
                )
                self._remove_image_text_terms(fallback_prompts)
                # AI の答えが無かった文は、簡易の指示文のまま有料の絵を描かず、作り直せる形で残す（2026-12-23）
                silent = set(fallback_stats.get("silent") or ())
                if silent:
                    fail_count += len(silent)
                    self._log("websearch", f"指示文を作るAIが応答しなかった {len(silent)} 件は、描かずに残しました",
                              "この場面の「作り直す」を押すと、指示文から作り直します")
                for r in fallback_prompts:
                    if stand_in[r["no"]] == "realphoto" and self.realphoto_after_photo:
                        r["prompt"] = r.get("prompt", "") + "\n\n" + STAND_IN_PHOTO_RULE  # 作り直す時も同じ決まりで描く
                    self._update_row(
                        r["no"],
                        prompt_fallback=bool(r.get("prompt_fallback")),
                        prompt=r.get("prompt", ""),
                        allowed_terms=r.get("allowed_terms", []),
                        type=drawn_as(r),
                        suasi_pose=r.get("suasi_pose", ""),
                        suasi_pose_reason=r.get("suasi_pose_reason", ""),
                        **({"route": drawn_as(r), "diagram_blueprint": plan_of(r)} if scene_plan.is_planned(r) else {}),
                    )
                    if r["no"] in silent:
                        self._update_row(r["no"], status="failed",
                                         error="指示文を作るAIが応答しなかったため、まだ描いていません。「作り直す」で描けます。")
                    else:
                        fallback_targets.append(fallback_target(r))

                def on_web_fallback_event(info: dict):
                    no = info.get("index", 0)
                    status = info.get("status", "")
                    update = {"status": status, "error": info.get("error") or ""}
                    if status == "ok":
                        update["filename"] = info.get("filename")
                    self._update_row(no, **update)
                    if status in ("ok", "failed"):
                        gt = info.get("grand_total") or 0
                        done = (info.get("completed_total") or 0) + (info.get("failed_total") or 0)
                        if gt:
                            pct = 93 + int(done / gt * 4)
                            self._progress(3, f"Web未取得分をAI代替生成中（{done}/{gt}）...", min(97, pct))

                self._stop_point()
                fallback_boards = self._draw_boards(fallback_targets)
                if fallback_boards:
                    success_count += len(fallback_boards)
                    drawn_by_code = {t["index"] for t, _ in fallback_boards}
                    fallback_targets = [t for t in fallback_targets if t["index"] not in drawn_by_code]
                if fallback_targets:
                    fb_concurrency = min(eff_concurrency, 3)
                    web_fallback_results = draw(self.provider, fallback_targets, fb_concurrency, on_web_fallback_event)
                    web_fallback_results = self._redo_brief_failures(
                        web_fallback_results, fallback_targets,
                        lambda _provider, targets, *rest: draw(self.provider, targets, *rest), fb_concurrency)
                    fb_success = sum(1 for r in web_fallback_results if r.get("success"))
                    fb_fail = len(web_fallback_results) - fb_success
                    success_count += fb_success
                    fail_count += fb_fail
                    results.extend(web_fallback_results)
                    self._log("websearch", f"AI代替生成完了: 成功 {fb_success} / 失敗 {fb_fail}")
            success_count += len(reused_fallback) + len(reused_boards)
            self._stop_point()
            # 写真の代わりに描いた分も、ほかの AI の絵と同じ見直しを通す（以前は実写風の代替を見ていなかった）
            reused = [st for st in reused_fallback if not self._review_settled(st)]
            drew = any(r.get("success") for r in web_fallback_results)
            if self.verify_diagrams and (fallback_boards or reused_boards):
                try:
                    self._review_boards(fallback_boards + [(fallback_target(st), st["filename"]) for st in reused_boards],
                                        (fallback_prompts if missing_web_rows else []) + reused_boards, rows, client, title, title)
                except Exception as e:
                    self._log("verify", f"代わりにコードで描いた図の見直しをスキップ（{str(e)[:80]}）")
            if self.verify_diagrams and (reused or drew):
                summary = analysis.get("summary", "")
                theme = f"{title}（{summary}）" if summary else title
                made = web_fallback_results + [{"success": True, "index": st["no"], "filename": st["filename"]} for st in reused]
                stand_ins = fallback_targets + [fallback_target(st) for st in reused]
                try:
                    if any(t["type"] == "diagram" for t in stand_ins):
                        self._verify_and_fix(made, stand_ins, gemini_key, openai_key, theme=theme)
                except Exception as e:
                    self._log("verify", f"代わりに描いた図の見直しをスキップ（{str(e)[:80]}）")
                try:  # 図の見直しでエラーが出ても、イラストと実写風は見る
                    self._flag_check_ai_images(made, stand_ins, theme=theme, keys=(gemini_key, openai_key))
                except Exception as e:
                    self._log("verify", f"代わりに描いた絵の見直しをスキップ（{str(e)[:80]}）")
            if self.verify_diagrams and (reused_fallback or drew):
                try:
                    # 写真の代わりに描いた絵にも人物は出る。腕・手も、ほかの絵と同じように見る（2026-12-23）
                    self._check_limbs(
                        web_fallback_results + [{"success": True, "index": st["no"], "filename": st["filename"]} for st in reused_fallback],
                        fallback_targets + [fallback_target(st) for st in reused_fallback], keys=(gemini_key, openai_key))
                except Exception as e:
                    self._log("verify", f"代わりに描いた絵の腕・手の検品をスキップ（{str(e)[:80]}）")
                self._stop_point()

        try:
            self._add_photo_cards(rows, client, title)
        except Exception as e:
            self._log("error", f"写真の札をスキップしました（{str(e)[:80]}）。写真はそのまま使えます。")
        self._stop_point()

        # ===== マニフェスト =====
        with self._rows_lock:
            final_rows = sorted(self._rows_state.values(), key=lambda x: x.get("no", 0))

        # rows_progress から Web URL がついた行数を再カウント（accumulator と二重チェック）
        web_count_from_rows = sum(1 for r in final_rows if r.get("web_source_url"))
        web_count_from_acc = len(web_results_accumulator)
        web_count_final = max(web_count_from_rows, web_count_from_acc)

        self._log("websearch",
                  f"Web 画像取得集計: accumulator={web_count_from_acc} / rows={web_count_from_rows}")

        generated_results = [r for r in results if r.get("success")]
        provider_counts = Counter(r.get("provider", "unknown") for r in generated_results)
        provider_failed_counts = Counter(r.get("provider", "unknown") for r in results if not r.get("success"))
        generated_type_counts = Counter(r.get("type", "unknown") for r in generated_results)
        route_counts = Counter((r.get("route") or "unknown") for r in final_rows)
        status_counts = Counter((r.get("status") or "pending") for r in final_rows)
        engine_counts = Counter((r.get("engine") or "unknown") for r in final_rows)
        rendered_ok_count = sum(
            1 for r in final_rows
            if r.get("engine") == "render" and r.get("status") == "ok" and r.get("filename")
        )
        web_local_count = sum(1 for r in final_rows if r.get("web_local_file"))
        ai_image_count = len(generated_results)

        cost_audit = {
            "channel_id": self.channel_id,
            "base_provider": self.provider,
            "type_providers": self.type_providers,
            "openai_quality": self.openai_quality,
            "openai_model": self.openai_model,
            "gemini_thinking_level": self.gemini_thinking_level,
            "gemini_image_size": self.gemini_image_size,
            "chart_engine": self.chart_engine,
            "allow_charts": self.allow_charts,
            "map_engine": self.map_engine,
            "intro_visual_boost": self.intro_visual_boost,
            "map_route_limit": self.map_route_limit,
            "realistic_route_min": self.realistic_route_min,
            "no_image_text": self.no_image_text,
            "photo_source": self.photo_source,
            "web_search_profile": self.web_search_profile,
            "verify_diagrams": self.verify_diagrams,
            "style_lock": self.style_lock,
            "allow_ai_realphoto": self.allow_ai_realphoto,
            "style_check": self.style_check,
            "provider_generated_counts": dict(provider_counts),
            "provider_failed_counts": dict(provider_failed_counts),
            "generated_type_counts": dict(generated_type_counts),
            "route_counts": dict(route_counts),
            "status_counts": dict(status_counts),
            "engine_counts": dict(engine_counts),
            "rendered_ok_count": rendered_ok_count,
            "ai_image_count": ai_image_count,
            "web_results_count": web_count_final,
            "web_local_count": web_local_count,
            "web_fallback_generated": sum(1 for r in web_fallback_results if r.get("success")),
            "optimization_notes": {
                "programmatic_render_saved_images": rendered_ok_count,
                "commons_or_web_images_saved_ai": web_local_count,
                "verify_model": "claude-haiku-4-5" if self.verify_diagrams else "",
                "prompter_model": PROMPTER_MODEL,   # 画像プロンプト・図解設計
                "extract_model": EXTRACT_MODEL,     # chart数値・map地図データ抽出
            },
        }

        # ===== 制作資料パック（sources.html / sources.md）を書き出す =====
        has_source_pack = False
        if self.build_source_pack:
            # 元ネタ動画の収集完了を待つ（最大5分・ベストエフォート）
            if not self._wait_or_stop(source_videos_done.wait, 300):
                self._log("sources", "元ネタ動画の収集が終わらないため、集まった分だけで資料を作ります")
            try:
                with self._rows_lock:
                    rows_for_pack = sorted(self._rows_state.values(), key=lambda x: x.get("no", 0))
                self._write_source_pack(
                    title, chapters, rows_for_pack, source_videos,
                    list(web_results_accumulator),
                )
                has_source_pack = True
                self._log("sources", "制作資料パック（sources.html / sources.md）を書き出しました")
            except Exception as e:
                self._log("sources", f"資料パックの書き出しに失敗（{str(e)[:80]}）")

        manifest = {
            "title": title,
            "summary": analysis.get("summary", ""),
            "keywords": analysis.get("keywords", []),
            "has_source_pack": has_source_pack,
            "user_instructions": self.user_instructions,
            "provider": self.provider,
            "openai_quality": self.openai_quality,
            "openai_model": self.openai_model,
            "gemini_thinking_level": self.gemini_thinking_level,
            "gemini_image_size": self.gemini_image_size,
            "type_providers": self.type_providers,
            "style_preset": self.style_preset,
            # 個別の作り直しでも、このジョブと同じ世界観・ロックで描くために残す
            "worldview_desc": self.worldview_desc,
            "style_lock": self.style_lock,
            "allow_ai_realphoto": self.allow_ai_realphoto,
            "realphoto_after_photo": self.realphoto_after_photo,
            "style_check": self.style_check,
            "channel_id": self.channel_id,
            "route_mode": self.route_mode,
            "concurrency": self.concurrency,
            "total_sentences": total_sentences,
            "max_diagrams": self.max_diagrams,
            "generation_batch_size": self.generation_batch_size,
            "generation_batch_mode": self.generation_batch_mode,
            "web_image_count": self.web_image_count,
            "auto_web_photos": self.auto_web_photos,
            "ai_route_count": len(ai_rows),
            "web_photo_count": len(web_photo_rows),
            "skip_route_count": len(skip_rows),
            "generated": success_count,
            "failed": fail_count,
            # AI の指示文が間に合わず、簡易の指示で描いた絵（完了の知らせと画面に枚数を出す）
            "simple_prompts": sum(1 for r in final_rows if r.get("prompt_fallback") and r.get("filename")),
            "web_fallback_generated": sum(1 for r in web_fallback_results if r.get("success")),
            "skipped_decorative": skipped_decorative,
            "thinned": thinned_count,  # 均等配置のため間引かれた数
            "web_results_count": web_count_final,
            "cost_audit": cost_audit,
            "rows": final_rows,
            "chapters": [{"title": c["title"], "block_count": len(c["blocks"])} for c in chapters],
            "completed_at": datetime.now().isoformat(),
        }
        self._stop_point()  # ここから先は完成として書き出す（完了の記録があると再開できない）
        save_json(self.output_dir / "manifest.json", manifest)

        # CSV。完了の記録の後なので、ここで失敗しても完成のままにする（以前は「エラー」なのに再開も断られた）
        try:
            self._write_csv(self.output_dir / "result.csv", final_rows)
        except Exception as e:
            self._log("warn", f"一覧表（CSV）の書き出しに失敗しました: {str(e)[:80]}")

        # HTML ギャラリー（画像を埋め込んだ表。開けばぱっと全体を見渡せる）
        self._write_gallery(self.output_dir / "result.html", final_rows, title)

        self._progress(4, f"完了: 図解 {success_count} / Web {web_count_final} / 全 {total_sentences} 文", 100)
        return manifest

    def _write_gallery(self, path: Path, rows: list, title: str):
        """画像を埋め込んだ HTML ギャラリーを出力（相対パスで自己完結）"""
        import html as _html

        def cell_img(r):
            fn = r.get("filename") or r.get("web_local_file") or ""
            if fn:
                return f'<img src="images/{_html.escape(fn)}" loading="lazy">'
            st = r.get("status", "")
            if st == "skipped" or r.get("route") == "skip":
                return '<span class="no">—（スキップ）</span>'
            return '<span class="no">（画像なし）</span>'

        parts = [f"""<!DOCTYPE html><html lang="ja"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_html.escape(title)} - 画像ギャラリー</title>
<style>
 body{{font-family:'Hiragino Sans','Noto Sans JP',sans-serif;margin:0;padding:24px;background:#f8fafc;color:#1f2937}}
 h1{{font-size:20px;margin:0 0 16px}}
 table{{border-collapse:collapse;width:100%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.1)}}
 th,td{{border:1px solid #e5e7eb;padding:8px;vertical-align:top;font-size:13px}}
 th{{background:#f1f5f9;position:sticky;top:0;text-align:left}}
 td.no{{text-align:center;color:#9ca3af;font-family:monospace;width:48px}}
 td.chap{{font-weight:600;color:#0e7490;width:120px}}
 td.sent{{max-width:340px}}
 td.img{{width:340px;text-align:center}}
 td.img img{{max-width:320px;max-height:180px;border-radius:6px;border:1px solid #e5e7eb}}
 .src{{display:inline-block;font-size:11px;padding:1px 6px;border-radius:4px;background:#eef2ff;color:#4338ca}}
 .no{{color:#cbd5e1;font-size:12px}}
 a{{color:#7c3aed}}
</style></head><body>
<h1>{_html.escape(title)} — 画像ギャラリー（全 {len(rows)} 文）</h1>
<table><thead><tr>
<th>№</th><th>章</th><th>センテンス</th><th>ソース</th><th>画像</th>
</tr></thead><tbody>"""]

        # 冒頭の固定画像（あれば先頭に）
        def _find_fixed(slot):
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                if (self.images_dir / f"{slot}{ext}").exists():
                    return f"{slot}{ext}"
            return None
        intro_fn = _find_fixed("intro")
        outro_fn = _find_fixed("outro")
        if intro_fn:
            parts.append(
                f'<tr style="background:#ecfeff"><td class="no">▶</td><td class="chap">冒頭固定</td>'
                f'<td class="sent">（差し込み画像・冒頭）</td><td><span class="src">固定</span></td>'
                f'<td class="img"><img src="images/{intro_fn}" loading="lazy"></td></tr>'
            )

        last_chap = None
        for r in rows:
            chap = r.get("chapter_title", "")
            chap_show = chap if chap != last_chap else ""
            last_chap = chap
            route_label = self.ROUTE_LABELS.get(r.get("route", ""), r.get("route", ""))
            web_link = ""
            if r.get("web_source_url"):
                web_link = f'<br><a href="{_html.escape(r["web_source_url"])}" target="_blank">出典</a>'
            parts.append(
                f'<tr><td class="no">{r.get("no","")}</td>'
                f'<td class="chap">{_html.escape(chap_show)}</td>'
                f'<td class="sent">{_html.escape(r.get("sentence",""))}</td>'
                f'<td><span class="src">{_html.escape(route_label)}</span>{web_link}</td>'
                f'<td class="img">{cell_img(r)}</td></tr>'
            )
        # 終わりの固定画像（あれば末尾に）
        if outro_fn:
            parts.append(
                f'<tr style="background:#fef2f2"><td class="no">■</td><td class="chap">終わり固定</td>'
                f'<td class="sent">（差し込み画像・終わり/CTA）</td><td><span class="src">固定</span></td>'
                f'<td class="img"><img src="images/{outro_fn}" loading="lazy"></td></tr>'
            )
        parts.append("</tbody></table></body></html>")
        try:
            path.write_text("\n".join(parts), encoding="utf-8")
        except Exception as e:
            self._log("warn", f"ギャラリー出力に失敗: {str(e)[:80]}")

    # ルート → 日本語ラベル
    ROUTE_LABELS = {
        "web_photo": "Web写真",
        "realphoto": "実写風",
        "map": "地図",
        "diagram": "図解",
        "chart": "グラフ",
        "illustration": "イラスト",
        "skip": "スキップ",
        "": "",
    }

    def _render_charts(self, render_rows):
        """chart_spec を matplotlib で 1920x1080 PNG に描画（engine:render・LLM不使用）。

        数値の狂い・文字化けが構造的にゼロ。描画失敗は diagram(engine:ai) へ降格する。
        """
        try:
            from renderer import render_chart
        except Exception as e:
            self._log("error", f"renderer 読込失敗（{str(e)[:60]}）。chart は AI 生成へ降格。")
            for r in render_rows:
                r["route"] = "diagram"
                r["engine"] = "ai"
                self._update_row(r["no"], route="diagram", engine="ai")
            return
        done = 0
        for r in render_rows:
            no = r["no"]
            self._update_row(no, status="generating", engine="render")
            ok = render_chart(r.get("chart_spec"), self.images_dir / f"{no}.png", theme=self.chart_theme)
            if ok:
                # chart_spec を保存しておく（再生成で確実に同じグラフを描き直すため）
                self._update_row(no, status="ok", filename=f"{no}.png", engine="render",
                                 chart_spec=r.get("chart_spec"))
                done += 1
            else:
                r["route"] = "diagram"
                r["engine"] = "ai"
                self._update_row(no, route="diagram", engine="ai")
        self._log("renderer", f"chart レンダリング完了: {done} 枚（決定論・文字化けゼロ）")
        if self.chart_ai_restyle and done:
            # どのグラフも「データのみ」と「先生が紹介」の2つの版を持つ（2026-09-28 社長・新居先生）。
            # 実データのグラフ（chart_research）は「データのみ」を使う。2026-09-27 社長「この場合は
            # 新居先生のイラストなしで、グラフの数字などがはっきり見れるようにしようか。グラフの精度は大切」
            # 上限を超えても実データのグラフが先に版を持てるよう、先に並べる。
            charts = [r for r in render_rows if r.get("engine") == "render"]
            charts.sort(key=lambda r: not (r.get("chart_spec") or {}).get("research"))
            self._restyle_charts(charts)

    def _reuse_rendered(self, rows, finished, ai_route):
        """再開用: グラフ・地図の行を (これから描く行, 描画済みの行) に分ける。

        数字を抜き出せず AI の絵に回した行は、前回と同じ扱い（ai_route）に戻す。画像があるだけで描画済みと
        みなすと、AI が描いた絵が「正確に描いたグラフ」に化け、見直しからも外れる。
        """
        remaining, drawn = [], []
        for r in rows:
            before = finished.get(r["no"], {})
            fn = self._existing_image(r["no"], before.get("filename"))
            if fn and before.get("engine") == "ai":
                r["route"], r["engine"] = ai_route, "ai"
                self._update_row(r["no"], route=ai_route, engine="ai")
            elif fn:
                r["engine"] = "render"
                for key in ("chart_spec", "map_spec"):
                    if before.get(key):
                        r[key] = before[key]
                self._update_row(r["no"], status="ok", filename=fn, engine="render")
                drawn.append(r)
            else:
                remaining.append(r)
        return remaining, drawn

    def _keep_drawing_by_ai(self, rows, by_hand):
        """再開用: 前回、描く前の設計に回した数字の札は、AI の絵のまま続ける。残りの行を返す。

        数字を抜き出し直すと、答えが前回と変わった札だけがグラフになる。前回の設計も残っているので、見直しが
        グラフを設計と比べて「違う」とし、調べた実データのグラフを AI の絵で上書きしていた。
        """
        before = (load_json(self.output_dir / "prompts.json", {}) or {}).get("rows") or []
        # 設計を書く AI の答えが無く、簡易の指示文になった札も同じ（後で設計から頼み直す）
        planned = {r.get("no") for r in before if r.get("prompt") and (
            scene_plan.is_planned(r) or scene_plan.enabled(self.style_lock_text) and r.get("prompt_fallback"))} - set(by_hand)
        for r in rows:
            if r["no"] in planned:
                r["route"], r["engine"] = "diagram", "ai"
                self._update_row(r["no"], route="diagram", engine="ai")
        return [r for r in rows if r["no"] not in planned]

    def _plan_number_cards(self, rows):
        """値が1〜2個の数字の札は、グラフとして描かず、描く前の設計に回す（scene_plan）。残りの行を返す。

        「消費税」「ステルス値上げ」では、数字の札とグラフ41枚のうち、そのまま使えたのは1枚だった。
        人は、数字を大きくし、何の数字かを書き、比べる物を矢印か左右の並びにしていた。
        """
        cards = [r for r in rows if scene_plan.is_number_card(r.get("chart_spec"))]
        for r in cards:
            r["route"], r["engine"] = "diagram", "ai"
            r.pop("chart_spec", None)
            self._update_row(r["no"], route="diagram")
        if cards:
            self._log("router", f"数字の札 {len(cards)} 件を、描く前の設計に回しました（グラフとして描くのは {len(rows) - len(cards)} 件）")
        return [r for r in rows if r.get("engine") == "render"]

    def _research_charts(self, rows):
        """数字カードになる文から上限 chart_research_max 件を選び、出典のある実データのグラフにする。

        大人の学び直しTVの素材レポートと同じ考え方（chart_research.py）。調べられなかった・原稿の数字が
        入らない・出典が無いものは、今の数字カードのまま。失敗しても生成は止めない。
        """
        try:
            from chart_research import research_charts
            self._progress(2, "グラフの実データを調べています...", 21)
            found = research_charts(rows, title=getattr(self, "_video_title", ""),
                                    max_n=self.chart_research_max, log=self._log)
        except Exception as e:
            self._log("chart_research", f"実データの調査を省略（{str(e)[:80]}）。数字カードのまま")
            return
        for r in rows:
            spec = found.get(r["no"])
            if spec:
                r["chart_spec"] = spec
                self._update_row(r["no"], chart_research=spec.get("research"))

    def _restyle_charts(self, rows, already=0):
        """コードで描いたグラフを、数字そのままで番組の絵柄に描き直す（AI清書・chart_restyle.py）。

        描き直した絵の数字が元のグラフと1つでも違えば、コードのグラフのまま使う。
        already は、再開した回で前回までに描き直した枚数（1回の上限に数える）。
        """
        openai_key = getattr(self, "_resolved_openai_key", "")
        if not openai_key:
            self._log("chart_restyle", "OpenAI キーが無いため、グラフの描き直しを省略")
            return
        try:
            import openai
            from chart_restyle import restyle_chart_file, CHART_RESTYLE_MAX
            from generator import resolve_openai_image_model, backdrop_key
            openai_client = openai.OpenAI(api_key=openai_key, timeout=300, max_retries=1)
            verify_client = get_anthropic_client(self.anthropic_key)
        except Exception as e:
            self._log("chart_restyle", f"グラフの描き直しを省略（準備に失敗: {str(e)[:80]}）")
            return
        model = resolve_openai_image_model(self.openai_model)
        limit = max(0, CHART_RESTYLE_MAX - already)
        self._progress(2, f"グラフ {min(len(rows), limit)} 枚を番組の絵柄に描き直し中...", 22)

        def one(r):
            try:
                res = restyle_chart_file(
                    self.images_dir, r["no"], openai_client=openai_client, verify_client=verify_client,
                    model=model, quality=self.openai_quality, style_lock_text=self.style_lock_text,
                    reference_path=self.character_ref_path, sentence=r.get("sentence", ""),
                    log=self._log, keep_plain=bool((r.get("chart_spec") or {}).get("research")),
                    backdrop=backdrop_key({**r, "index": r["no"]}))
            except Exception as e:
                res = {"restyled": False, "reason": str(e)[:80], "variants": ["plain"], "variant": "plain"}
            self._update_row(r["no"], chart_restyled=res.get("variant") == "screen",
                             chart_variants=res.get("variants") or ["plain"],
                             chart_variant=res.get("variant") or "plain",
                             chart_restyle_note=res.get("reason", ""))
            return res

        # 1枚ずつ進める。9/27 18:27、215文の回で3枚同時に描き直した直後に本番（512MB）が
        # メモリ不足で落ち、その回が「生成中」のまま止まった。1枚ごとにメモリを手放す。
        # 1回の上限は CHART_RESTYLE_MAX 枚（残りはコードのグラフ）。
        import gc
        results = []
        for r in rows[:limit]:
            if self._stopped():
                break  # 残りは再開した時に描き直す
            results.append(one(r))
            gc.collect()
        n_ok = sum(1 for x in results if x.get("restyled"))
        self._log("chart_restyle", f"「先生が紹介」の版: {n_ok} / {len(rows)} 枚（ほかは「データのみ」だけ）")
        if len(rows) > limit:
            self._log("chart_restyle", f"上限 {CHART_RESTYLE_MAX} 枚を超えた分はコードのグラフのまま（1枚ずつ作り直せます）")

    def _render_maps(self, render_rows):
        """map_spec を Natural Earth GeoJSON + matplotlib で描画（engine:render・LLM不使用）。

        国境が正確（AI の航空写真風のデタラメ国境を排除）。失敗は illustration(ai) へ降格。
        """
        try:
            from renderer import render_map
        except Exception as e:
            self._log("error", f"renderer 読込失敗（{str(e)[:60]}）。map は AI 生成へ降格。")
            for r in render_rows:
                r["route"] = "illustration"
                r["engine"] = "ai"
                self._update_row(r["no"], route="illustration", engine="ai")
            return
        done = 0
        for r in render_rows:
            no = r["no"]
            self._update_row(no, status="generating", engine="render")
            ok = render_map(r.get("map_spec"), self.images_dir / f"{no}.png", theme=self.chart_theme)
            if ok:
                # map_spec を保存しておく（再生成で確実に同じ地図を描き直すため）
                self._update_row(no, status="ok", filename=f"{no}.png", engine="render",
                                 map_spec=r.get("map_spec"))
                done += 1
            else:
                r["route"] = "illustration"
                r["engine"] = "ai"
                self._update_row(no, route="illustration", engine="ai")
        self._log("renderer", f"map レンダリング完了: {done} 枚（正確な国境）")

    # 見直しは全数を終わらせる（2026-12-22 社長「作って本番に入れて」）。実測は1枚13〜25秒・3並列なので、
    # 1枚20秒の枠は実際の2倍以上ある。枠は PC が止まった時に、いつまでも待たないためだけに使う。
    # 以前の図解1枚3秒の枠では、「消費税２」の66枚のうち12枚が時間切れで見直されなかった。
    REVIEW_SECONDS_PER_IMAGE = 20.0
    REVIEW_SECONDS_MIN = 300.0
    REVIEW_SECONDS_MAX = 3600.0
    REVIEW_GIVE_UP = 6  # 続けてこの枚数を判定できなければ、判定役が止まっているとみて残りを待たない
    REVIEW_PARALLEL = 3  # 縮小済み画像 + 512MB 環境でのピークメモリ削減
    # イラストを描き直す文字・数字の誤り（言い回しや構図の好みでは描き直さない）
    REDRAW_TAGS = frozenset({"unreadable_text", "factual_risk"})

    def _review_all(self, items, call, on_verdict, label="見直し", parallel=0):
        """items を並列で全部見直し、1枚ずつ on_verdict(t, v) に渡す。戻り値は確認できた枚数。

        1枚の失敗はその1枚だけ「未確認」のまま残す。PCワーカーの生存確認が一瞬途切れた（worker_unavailable）
        時は、20秒待って1回だけやり直す（本番試験で、動いていたワーカーを3件だけ「不在」と判定した）。
        """
        import time as _time
        from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as _FutTimeout

        budget = min(self.REVIEW_SECONDS_MAX, max(self.REVIEW_SECONDS_MIN, len(items) * self.REVIEW_SECONDS_PER_IMAGE))
        deadline = _time.monotonic() + budget

        def one(t):
            try:
                return call(t)
            except Exception as e:
                if getattr(e, "reason", "") != "worker_unavailable" or deadline - _time.monotonic() < 60:
                    raise
                _time.sleep(20)
                return call(t)

        checked = failed = 0
        if self._stopped():
            self._log("verify", f"止めた回なので、{label}は行いません（未確認のまま残します）")
            return checked
        ex = ThreadPoolExecutor(max_workers=parallel or self.REVIEW_PARALLEL)
        try:
            futs = {ex.submit(one, t): t for t in items}
            for f in as_completed(futs, timeout=budget):
                if self._stopped():
                    self._log("verify", f"止めたので、{label}を途中で終えます（{checked}/{len(items)} 枚を確認。残りは未確認です）")
                    break
                try:
                    v = f.result()
                except Exception as e:
                    self._log("error", f"{label}のエラー（№{futs[f]['index']}）: {str(e)[:80]}")
                    failed += 1
                    if failed >= self.REVIEW_GIVE_UP:
                        self._log("verify", f"判定役が続けて応答しないため、{label}を打ち切りました"
                                            f"（{checked}/{len(items)} 枚を確認。残りは未確認です）")
                        break
                    continue
                checked, failed = checked + 1, 0
                on_verdict(futs[f], v)
                if checked % 20 == 0:
                    self._progress(3, f"{label}中（{checked}/{len(items)} 枚）...", 90)
        except _FutTimeout:
            self._log("verify", f"{label}は時間の上限（{int(budget // 60)}分）で打ち切りました"
                                f"（{checked}/{len(items)} 枚を確認。残りは未確認です）")
        finally:
            # 残りの未実行タスクはキャンセル。実行中スレッドは待たずに先へ進む。
            ex.shutdown(wait=False, cancel_futures=True)
            import gc as _gc
            _gc.collect()  # 検証で使った画像バッファを解放
        return checked

    def _draw_boards(self, targets: list) -> list:
        """図の設計（scene_plan の board）がある場面を、画像AIに頼まず、コードで描く（2027-01-01）。

        「株価予想」で人が外で作り直した図の多くは、札・台・式・矢印・メーターを、正確な文字で組んだ物だった。
        戻り値は [(対象, ファイル名)]。描けなかった場面は board を外すので、画像AIが同じ内容の指示文で描く。
        """
        from generator import backdrop_key
        drawn = []
        for t in targets:
            board = scene_plan.board_of(t)
            if not board:
                continue
            if self._stopped():
                break
            no = t["index"]
            try:
                self._draw_board(no, board, backdrop_key(t))
            except Exception as e:
                self._log("renderer", f"№{no} の図をコードで描けなかったため、画像AIに回します（{str(e)[:80]}）")
                t["diagram_blueprint"] = {k: v for k, v in t["diagram_blueprint"].items() if k != "board"}
                self._update_row(no, diagram_blueprint=t["diagram_blueprint"])
                continue
            self._update_row(no, status="ok", filename=f"{no}.png", engine="render", error="")
            drawn.append((t, f"{no}.png"))
        if drawn:
            self._log("renderer", f"図 {len(drawn)} 枚をコードで描きました（文字は正確・画像代なし）")
        return drawn

    def _draw_board(self, no, board: dict, backdrop: int):
        import board_draw
        board_draw.draw(board, self.images_dir / f"{no}.png", tint=board_draw.tint_for(self.style_lock_text, backdrop), key=no)

    def _review_boards(self, boards: list, prompt_rows: list, script: list, client, title: str, theme: str):
        """コードで描いた図を見直す。意味の違いがあれば、設計を1回だけ書き直してコードで描き直し、もう一度見直す。戻り値は描き直した枚数。

        画像AIには描き直させない（文字や形が崩れ、同じ絵柄の続きが途切れるため）。残った点は理由を付けて⚠にする。
        """
        from concurrent.futures import ThreadPoolExecutor
        from generator import backdrop_key
        from prompter import replan_board
        boards = [(t, fn) for t, fn in boards if not self._review_settled(self._rows_state[t["index"]])]
        if not boards:
            return 0
        try:
            reviewer = get_anthropic_client(self.anthropic_key).with_options(max_retries=1, timeout=60.0)
        except Exception as e:
            self._log("verify", f"コードで描いた図の見直しをスキップ（APIクライアント初期化失敗: {str(e)[:60]}）")
            return 0
        names, wrong = {t["index"]: fn for t, fn in boards}, []
        for no in names:
            self._update_row(no, verify_issue=True, verify_status="unverified", verify_reason="内容検査は未確認")
        self._log("verify", f"コードで描いた図 {len(boards)} 枚の意味を確かめます")

        def judge(t):
            return self._verify_target(reviewer, t, theme, names[t["index"]])

        def on_verdict(t, v, before=""):
            no = t["index"]
            if v.get("verified") is False:
                self._update_row(no, verify_reason=v.get("reason", "未確認"))
            elif v.get("ok"):
                self._update_row(no, verify_issue=False, verify_status="pass", verify_reason=v.get("reason", ""), verify_issue_tags=[])
            else:
                if not before:
                    wrong.append((t, v))
                self._update_row(no, verify_issue=True, verify_status="needs_fix", verify_reason=(before + v.get("reason", ""))[:120],
                                 verify_issue_tags=v.get("issue_tags", []))
                self._log("verify", f"№{no} 要修正: {v.get('reason', '')}")

        checked = self._review_all([t for t, _ in boards], judge, on_verdict, "コードで描いた図の見直し")
        self._log("verify", f"コードで描いた図の見直し: {checked}/{len(boards)} 枚を確認・要修正 {len(wrong)} 枚")
        if not wrong or self._stopped():
            return 0
        by_no = {r["no"]: r for r in prompt_rows}

        def again(item):
            t, v = item
            row = {**by_no.get(t["index"], {}), "no": t["index"], "sentence": t.get("excerpt", ""), "block_text": t.get("block_text", ""),
                   "diagram_blueprint": t["diagram_blueprint"]}
            try:
                hint = f"（{v['fix_hint']}）" if v.get("fix_hint") else ""
                return replan_board(client, row, title, self.worldview_desc, script, v.get("reason", "") + hint, self.user_instructions)
            except Exception as e:
                self._log("verify", f"№{t['index']} の図の設計を書き直せませんでした（{str(e)[:80]}）")

        with ThreadPoolExecutor(max_workers=4) as pool:
            answers = list(pool.map(again, wrong))
        redrawn = []
        for (t, _), made in zip(wrong, answers):
            if not made or self._stopped():
                continue
            no, plan = t["index"], {k: made[k] for k in ("prompt", "allowed_terms", "diagram_blueprint")}
            try:
                self._draw_board(no, scene_plan.board_of(made), backdrop_key(t))
            except Exception as e:
                self._log("renderer", f"№{no} の書き直した図を描けませんでした（{str(e)[:80]}）。前の図のままです")
                continue
            t.update(plan)
            by_no.get(no, {}).update(plan)
            self._update_row(no, **plan, verify_fixed=True, verify_issue=True, verify_status="unverified",
                             verify_reason="描き直した後の内容は未確認")
            redrawn.append(t)
        self._review_all(redrawn, judge, lambda t, v: on_verdict(t, v, "1回描き直しても残った点: "), "描き直した図の見直し")
        return len(redrawn)

    def _add_photo_cards(self, script: list, client, title: str) -> int:
        """写真と実写風の場面に、名前と要点の札を重ねる（photo_card・カラクリだけ）。見直しが全部済んだ後に行う。戻り値は枚数。

        人が直した場面には付けない。元の写真は {番号}_plain に残り、素材の画面で選び直せる。
        """
        import time as _time
        from concurrent.futures import ThreadPoolExecutor
        import photo_card
        if not photo_card.enabled(self.style_lock_text) or self._stopped():
            return 0
        with self._rows_lock:
            state = {no: dict(r) for no, r in self._rows_state.items()}
        words = {r["no"]: r for r in script}
        scenes = [{**words.get(no, {}), **r, "no": no} for no, r in sorted(state.items())
                  if r.get("status") == "ok" and r.get("filename") and not r.get("hand_fixed")
                  and (r.get("type") == "realphoto" and r.get("route") == "realphoto"
                       or r.get("route") == "web_photo" and r.get("filename") == r.get("web_local_file"))
                  and not photo_card.has(r, self.images_dir)]
        if not scenes:
            return 0
        self._progress(3, f"写真 {len(scenes)} 枚に、名前と要点の札を付けています...", 97)
        deadline, silent = _time.monotonic() + min(900, 120 + 15 * len(scenes)), []

        def one(r):
            if self._stopped() or _time.monotonic() > deadline or len(silent) >= self.REVIEW_GIVE_UP:
                return 0
            try:
                card = photo_card.ask(client, self.images_dir / r["filename"], r, script, title, PROMPTER_MODEL)
                silent.clear()
                if card and not self._stopped():
                    self._update_row(r["no"], **photo_card.put(self.images_dir, r["filename"], card))
                    return 1
            except Exception as e:
                silent.append(r["no"])
                self._log("renderer", f"№{r['no']} の写真に札を付けられませんでした（{str(e)[:80]}）。写真のままです")
            return 0

        with ThreadPoolExecutor(max_workers=4) as pool:
            done = sum(pool.map(one, scenes))
        self._log("renderer", f"写真 {done}/{len(scenes)} 枚に札を付けました（札の無い写真も残しています）")
        return done

    def _verify_target(self, client, t, theme, filename="", **style_kwargs):
        """1枚を原稿の文脈（テーマ・章・前後段落）と照らす。"""
        from verifier import verify_image
        terms = t.get("allowed_terms")
        if t.get("type") == "realphoto":
            terms = [*(terms or []), photo_mark.TEXT]  # 右上に入れた印。余計な文字と見て描き直さないように
        if scene_plan.is_planned(t):
            style_kwargs.setdefault("diagram_blueprint", t["diagram_blueprint"])  # 場面の絵も、設計と照らして見る
        if layout_check.wanted(self.style_lock_text, t.get("type", "diagram")) and not scene_plan.board_of(t):
            style_kwargs["layout"] = True
        return verify_image(
            client, self.images_dir / (filename or f"{t['index']}.png"), t.get("excerpt", ""), t.get("type", "diagram"),
            allowed_terms=terms, block_context=t.get("block_text", ""),
            chapter=t.get("section", ""), theme=theme, **style_kwargs)

    def _verify_and_fix(self, results, generation_targets, gemini_key, openai_key, theme=""):
        """生成した図解を全部 ASTRA CLI で見直し、修正点が明確なら1回だけ描き直して、もう一度見直す。

        見直しは補助の工程なので、ジョブの完了は止めない（時間の上限・1枚ごとの失敗は未確認として残す）。
        サブスクCLIのみ使用。未確認の画像は描き直さない。
        """
        from verifier import DEFAULT_VERIFY_TYPES

        # チャンネル別 Anthropic キーを使う。固まっても素早く諦めるためリトライ抑制。
        try:
            client = get_anthropic_client(self.anthropic_key).with_options(
                max_retries=1, timeout=60.0)
        except Exception as e:
            self._log("verify", f"検証をスキップ（APIクライアント初期化失敗: {str(e)[:60]}）")
            return

        targets_by_no = {t["index"]: t for t in generation_targets}
        verify_list = [t for t in (targets_by_no.get(r.get("index")) for r in results if r.get("success"))
                       if t and t.get("type") in DEFAULT_VERIFY_TYPES]
        if not verify_list:
            return
        for t in verify_list:
            self._update_row(t["index"], verify_issue=True, verify_status="unverified", verify_reason="内容検査は未確認")
        self._progress(3, f"図解の意味を検証中（0/{len(verify_list)} 枚）...", 90)
        self._log("verify", f"図解 {len(verify_list)} 枚の意味を ASTRA CLI で全部検証します")

        ng, looks = [], []

        def on_verdict(t, v):
            if v.get("verified") is False:
                self._update_row(t["index"], verify_issue=True, verify_status="unverified",
                                 verify_reason=v.get("reason", "未確認"))
            elif not v.get("ok"):
                if v.get("fix_hint", "").strip():
                    ng.append((t, v))
                self._update_row(t["index"], verify_issue=True, verify_status="needs_fix",
                                 verify_reason=v.get("reason", ""), verify_issue_tags=v.get("issue_tags", []))
                self._log("verify", f"№{t['index']} 要修正: {v.get('reason','')}")
            elif self._looks(v):
                looks.append((t, v))
                self._flag_looks(t["index"], v)
            else:
                self._update_row(t["index"], verify_issue=False, verify_status="pass", verify_reason=v.get("reason", ""))

        checked = self._review_all(
            verify_list, lambda t: self._verify_target(client, t, theme, diagram_blueprint=t.get("diagram_blueprint", {})),
            on_verdict, "図解の見直し")
        self._log("verify", f"図解の見直し: {checked}/{len(verify_list)} 枚を確認・要修正 {len(ng)} 枚")
        if ng:
            self._redraw_and_recheck(ng, (gemini_key, openai_key), client, theme=theme)
        self._tidy_looks(looks, (gemini_key, openai_key), client, theme=theme)

    # 見た目の基本だけを直す上限（1ジョブ）。1枚につき画像1枚分の料金がかかる
    LOOKS_FIX_MAX = 30

    @staticmethod
    def _looks(verdict: dict) -> str:
        """見た目の基本で直す所（layout_check）。無ければ空。"""
        return "／".join((verdict.get("layout") or {}).get("problems") or [])

    def _flag_looks(self, no, verdict: dict, before: str = ""):
        self._update_row(no, verify_issue=True, verify_status="needs_fix", verify_reason=(before + self._looks(verdict))[:120],
                         verify_issue_tags=["layout"])

    def _tidy_looks(self, failures, keys, client, theme=""):
        """意味も文字も合っていて、見た目の基本だけが外れた絵を、その絵のまま1回だけ直し、もう一度見直す（2026-12-30 カラクリ）。

        描き直すと構図ごと変わるので、手直しと同じ頼み方で見た目だけを直す。直した絵の意味・文字・画風が崩れた時と、
        確かめられなかった時は、元の絵に戻して⚠にする。
        """
        import shutil
        from concurrent.futures import ThreadPoolExecutor
        from image_files import new_version

        room = max(0, self.LOOKS_FIX_MAX - getattr(self, "_looks_fixed", 0))
        if not failures or self._stopped():
            return
        if len(failures) > room:
            self._log("verify", f"見た目の直しは上限 {self.LOOKS_FIX_MAX} 枚まで（残りの {len(failures) - room} 枚は⚠のまま）")
        failures = failures[:room]
        if not failures:
            return
        self._looks_fixed = getattr(self, "_looks_fixed", 0) + len(failures)
        self._log("verify", f"見た目だけが外れた {len(failures)} 枚を、その絵のまま直します",
                  "、".join(f"№{t['index']}: {self._looks(v)}" for t, v in failures[:8]))
        work = self.output_dir / "looks_after"  # images/ の外（ZIP・一覧に混ぜない）。終わったら消す

        def tidy(item):
            t, v = item
            no, fix = t["index"], v["layout"]["fix"]
            current, folder = self.images_dir / f"{no}.png", work / str(no)
            if self._stopped() or not current.exists():
                return no, None, None
            folder.mkdir(parents=True, exist_ok=True)
            drawn = run_parallel_generation(
                prompts=[{**t, "prompt": fix, "character": False, "edit_source": True, "edit_mode": "instruction_only",
                          "edit_instruction": fix, "edit_brief": fix}],
                channel_id=self.channel_id, output_dir=folder, provider=self._provider_for_target(t),
                gemini_api_key=keys[0], openai_api_key=keys[1], openai_quality=self.openai_quality,
                openai_model=self.openai_model, **self._gemini_options(), concurrency=1, style_preset=self.style_preset,
                reference_image_path=self.character_ref_path, edit_image_path=str(current), style_lock_text=self.style_lock_text,
                progress_callback=lambda info: None)
            made = (drawn or [{}])[0]
            if not made.get("success") or not made.get("filename"):
                return no, None, None
            style = self._style_check_kwargs() if t.get("type") == "illustration" else {}
            # 絵の場所は images/ からの道で渡す（直した絵は、確かめてから入れ替える）
            return no, folder / made["filename"], self._verify_target(
                client, t, theme, os.path.relpath(folder / made["filename"], self.images_dir), **style)

        passed = 0
        try:
            with ThreadPoolExecutor(max_workers=2) as ex:
                for item, future in [(f, ex.submit(tidy, f)) for f in failures]:
                    t, before = item
                    no = t["index"]
                    try:
                        no, picture, after = future.result()
                    except Exception as e:
                        self._log("verify", f"№{no} の見た目の直しを飛ばしました（{str(e)[:80]}）")
                        picture, after = None, None
                    if not picture or not after or after.get("verified") is False:
                        self._flag_looks(no, before)  # 直せなかった・確かめられなかった。元の絵のまま
                    elif not after.get("ok") or after.get("style_ok") is False:
                        self._flag_looks(no, before, "見た目を直すとほかの所が崩れたので元の画像のまま: ")
                    else:
                        with new_version(self.images_dir / f"{no}.png") as temporary:
                            shutil.copyfile(picture, temporary)
                        self._update_row(no, status="ok", filename=f"{no}.png", verify_fixed=True, limb_checked=False)
                        if self._looks(after):
                            self._flag_looks(no, after, "1回直しても残った点: ")
                        else:
                            passed += 1
                            self._update_row(no, verify_issue=False, verify_status="pass", verify_reason="見た目を直して確認済み",
                                             verify_issue_tags=[])
        finally:
            shutil.rmtree(work, ignore_errors=True)
        self._log("verify", f"見た目の直し完了: 合格 {passed}/{len(failures)} 枚"
                            + ("（残りは⚠で確認してください）" if passed < len(failures) else ""))

    def _redraw_and_recheck(self, failures, keys, client, theme=""):
        """要修正の絵を改善指示つきで1回だけ描き直し、描き直した絵をもう一度見直す（2026-12-22）。

        以前は描き直した絵を見直さず「再生成後の内容は未確認」のまま渡していた（「消費税２」で29枚）。
        それでも残った点は理由を付けて⚠にする。2回目の描き直しはしない（費用が膨らむのを防ぐ）。
        """
        if self._stopped():
            return  # 要修正の理由は付いている。描き直しは始めない
        gemini_key, openai_key = keys
        self._log("verify", f"{len(failures)} 枚を改善指示付きで描き直します")
        reasons = {t["index"]: v.get("reason", "") for t, v in failures}
        by_no, entries, redrawn = {t["index"]: t for t, _ in failures}, [], []
        for t, v in failures:
            entries.append({**t, "prompt": f"{t.get('prompt', '')}\n\nIMPROVE: {v.get('fix_hint', '')}"})
            self._update_row(t["index"], status="generating", verify_issue=True)

        def on_event(info):
            no, st = info.get("index", 0), info.get("status", "")
            if st == "ok":
                redrawn.append(no)
                self._update_row(no, status="ok", filename=info.get("filename"), verify_fixed=True, limb_checked=False, verify_issue=True,
                                 verify_status="unverified", verify_reason="描き直した後の内容は未確認")
            elif st == "failed":
                # 元の画像ファイルは残っている（生成成功時だけ上書きされる）
                self._update_row(no, status="ok", verify_issue=True, verify_status="needs_fix",
                                 verify_reason=f"描き直せず元の画像のまま: {reasons.get(no, '')}"[:120])
            elif st == "generating":
                self._update_row(no, status="generating")

        # 作り直しも最初と同じ画像モデルで描く（type_providers。例: 図解は gpt-image）。
        # 以前は主プロバイダで作り直していたため、作り直した図解だけ別モデルのタッチになり得た。
        try:
            for provider, group in self._group_by_provider(entries):
                run_parallel_generation(
                    prompts=group,
                    channel_id=self.channel_id,
                    output_dir=self.images_dir,
                    provider=provider,
                    gemini_api_key=gemini_key,
                    openai_api_key=openai_key,
                    openai_quality=self.openai_quality,
                    openai_model=self.openai_model, **self._gemini_options(),
                    concurrency=self.concurrency,
                    style_preset=self.style_preset,
                    progress_callback=on_event,
                    reference_image_path=self.character_ref_path,
                    style_lock_text=self.style_lock_text,
                )
        finally:
            for no in by_no:  # 途中で止まっても「生成中」のまま残さない（元の画像は有る）
                if self._rows_state.get(no, {}).get("status") == "generating":
                    on_event({"index": no, "status": "failed"})
        if not redrawn:
            return
        from verifier import DEFAULT_VERIFY_TYPES
        passed = []

        def on_verdict(t, v):
            no = t["index"]
            if v.get("verified") is False:
                self._update_row(no, verify_reason="描き直した後の確認を完了できませんでした（未確認）")
            elif v.get("ok") and v.get("style_ok") is not False and self._looks(v):
                self._flag_looks(no, v, "1回描き直しても残った点: ")
            elif v.get("ok") and v.get("style_ok") is not False:
                passed.append(no)
                self._update_row(no, verify_issue=False, verify_status="pass", verify_reason="描き直して確認済み",
                                 verify_issue_tags=[])
            else:
                self._update_row(no, verify_issue=True, verify_status="needs_fix",
                                 verify_reason=("1回描き直しても残った点: "
                                                + (self._verdict_reason(v) or v.get("reason", "")))[:120],
                                 verify_issue_tags=self._verdict_tags(v))

        def call(t):
            kwargs = ({"diagram_blueprint": t.get("diagram_blueprint", {})} if t.get("type") in DEFAULT_VERIFY_TYPES
                      else self._style_check_kwargs() if t.get("type") == "illustration" else {})
            return self._verify_target(client, t, theme, **kwargs)

        checked = self._review_all([by_no[no] for no in redrawn], call, on_verdict, "描き直した絵の見直し")
        self._log("verify", f"描き直し完了: {len(redrawn)}/{len(entries)} 枚・見直し {checked} 枚・合格 {len(passed)} 枚"
                            + ("（残りは⚠で確認してください）" if len(passed) < len(entries) else ""))

    def _flag_check_ai_images(self, results, generation_targets, theme="", keys=None):
        """図解以外の AI の絵（イラスト・実写風・地図から回した絵）を全部見直す。結果は verify_issue に立てる。

        対象は「図解として見る種類（DEFAULT_VERIFY_TYPES）ではない物すべて」。種類を並べて選ぶと、並びに無い絵が
        どちらの見直しからも漏れる（2026-12-22）。

        既存UIの「失敗・要確認だけ」フィルタ／章バッジがそのまま拾う。失敗してもジョブを止めない。
        keys=(gemini_key, openai_key) がある時は、次の2つだけ1回描き直して、もう一度見直す（2026-12-22）。
        - 文字・数字の誤り（REDRAW_TAGS）。意味のズレや見せ方の指摘は⚠だけ（描き直すと絵柄ごと変わるため）
        - 画風チェック（style_check）が有効なチャンネルで、世界観から外れたイラスト
        """
        from verifier import DEFAULT_VERIFY_TYPES
        targets_by_no = {t["index"]: t for t in generation_targets}
        files = {r["index"]: r["filename"] for r in results if r.get("success") and r.get("filename")
                 and r["index"] in targets_by_no and targets_by_no[r["index"]].get("type") not in DEFAULT_VERIFY_TYPES}
        checks = [targets_by_no[no] for no in files]
        if not checks:
            return
        for t in checks:
            self._update_row(t["index"], verify_issue=True, verify_status="unverified", verify_reason="内容検査は未確認")
        try:
            client = get_anthropic_client(self.anthropic_key).with_options(
                max_retries=1, timeout=60.0)
        except Exception as e:
            self._log("verify", f"軽量検品をスキップ（APIクライアント初期化失敗: {str(e)[:60]}）")
            return
        self._log("verify", f"イラスト・実写風 {len(checks)} 枚を全部見直します（文字・数字の誤り"
                            + ("と画風の外れ" if self.style_check else "") + "は1回描き直し・ほかは⚠のみ）")

        flagged, style_failures, text_failures, looks = [], [], [], []

        def on_verdict(t, v):
            style_bad = v.get("style_ok") is False
            if style_bad:
                style_failures.append((t, v))
            elif v.get("verified") is not False and not v.get("ok", True) and v.get("fix_hint", "").strip() \
                    and self.REDRAW_TAGS & set(v.get("issue_tags") or []):
                text_failures.append((t, v))
            if not v.get("ok", True) or style_bad:
                flagged.append(t["index"])
                self._update_row(
                    t["index"],
                    verify_issue=True,
                    verify_status="unverified" if v.get("verified") is False else "needs_fix",
                    verify_reason=self._verdict_reason(v) or v.get("reason", ""),
                    verify_issue_tags=self._verdict_tags(v),
                )
            elif self._looks(v):
                flagged.append(t["index"])
                looks.append((t, v))
                self._flag_looks(t["index"], v)
            else:
                self._update_row(t["index"], verify_issue=False, verify_status="pass", verify_reason=v.get("reason", ""))

        # 画風チェックはイラストだけ（基準画像＝人物イラストと比べる。実写は作り直しても実写のまま）
        checked = self._review_all(checks, lambda t: self._verify_target(
            client, t, theme, files[t["index"]],
            **(self._style_check_kwargs() if t.get("type") == "illustration" else {})), on_verdict, "イラストの見直し")
        self._log("verify",
                  f"イラストの見直し完了: ⚠{len(flagged)} 枚 / 確認 {checked}/{len(checks)} 枚"
                  + (f"（要確認 №{', '.join(map(str, flagged[:10]))}）" if flagged else ""))

        if style_failures and self.style_check and keys:
            try:
                self._regenerate_style_failures(style_failures, keys, client, theme=theme)
            except Exception as e:
                self._log("verify", f"画風の作り直しをスキップ（{str(e)[:80]}）。元の画像はそのまま使えます")
        if text_failures and keys:
            try:
                self._redraw_and_recheck(text_failures[:self.STYLE_FIX_MAX], keys, client, theme=theme)
            except Exception as e:
                self._log("verify", f"文字の誤りの描き直しをスキップ（{str(e)[:80]}）。元の画像はそのまま使えます")
        if looks and keys:
            try:
                self._tidy_looks(looks, keys, client, theme=theme)
            except Exception as e:
                self._log("verify", f"見た目の直しをスキップ（{str(e)[:80]}）。元の画像はそのまま使えます")

    def _regenerate_style_failures(self, failures, keys, client, theme=""):
        """画風チェックで世界観から外れた画像を 1 回だけ作り直し、もう一度だけ判定する。

        - 最初と同じ画像モデル・同じ世界観ロック・先生シーンは参照画像つきで描く
        - 作り直す前の画像を退避し、作り直しの点数が上がらなければ元に戻す（作り直しで悪くしない）
        - 作り直しに失敗しても元の画像を残す（行は ok のまま・理由に記録）
        - 作り直し後も外れていれば ⚠ で人の確認に回す（2回目の作り直しはしない）
        """
        import shutil

        if self._stopped():
            return  # 要修正の理由は付いている。描き直しは始めない
        gemini_key, openai_key = keys
        # 点数の低い（はっきり外れた）ものから作り直す
        failures = sorted(failures, key=lambda tv: tv[1].get("style_score") or 0)
        if len(failures) > self.STYLE_FIX_MAX:
            self._log("verify",
                      f"画風の作り直しは上限 {self.STYLE_FIX_MAX} 枚まで（{len(failures)} 枚が対象・残りは⚠のまま）")
        failures = failures[:self.STYLE_FIX_MAX]
        backup_dir = self.output_dir / "style_before"  # images/ の外（ZIP・一覧に混ぜない）
        backup_dir.mkdir(parents=True, exist_ok=True)
        entries = []
        for t, v in failures:
            entry = dict(t)
            entry["prompt"] = f"{t.get('prompt', '')}\n\nIMPROVE: {self._style_fix_hint(v)}"
            entries.append(entry)
            src = self.images_dir / f"{t['index']}.png"
            if src.exists():
                shutil.copy2(src, backup_dir / src.name)
            self._update_row(t["index"], status="generating", verify_issue=True)
        self._log("verify", f"画風が世界観から外れた {len(entries)} 枚を作り直します",
                  "、".join(f"№{t['index']}: {v.get('style_issue') or '画風違い'}" for t, v in failures[:8]))

        regenerated = []

        def on_event(info):
            no = info.get("index", 0)
            st = info.get("status", "")
            if st == "ok":
                regenerated.append(no)
                self._update_row(no, status="ok", filename=info.get("filename"), style_fixed=True, limb_checked=False)
            elif st == "failed":
                # 元の画像ファイルは残っている（生成成功時だけ上書きされる）
                self._update_row(no, status="ok", verify_issue=True, verify_status="needs_fix",
                                 verify_reason="画風の作り直しに失敗（元の画像のまま・要確認）")
            elif st == "generating":
                self._update_row(no, status="generating")

        for provider, group in self._group_by_provider(entries):
            run_parallel_generation(
                prompts=group,
                channel_id=self.channel_id,
                output_dir=self.images_dir,
                provider=provider,
                gemini_api_key=gemini_key,
                openai_api_key=openai_key,
                openai_quality=self.openai_quality,
                openai_model=self.openai_model, **self._gemini_options(),
                concurrency=min(self.concurrency, 3),
                style_preset=self.style_preset,
                progress_callback=on_event,
                reference_image_path=self.character_ref_path,
                style_lock_text=self.style_lock_text,
            )

        # 作り直した画像をもう一度だけ判定する（3並列）。点数が上がらなければ元の画像に戻す。
        import time as _time
        from concurrent.futures import ThreadPoolExecutor
        passed = restored = 0
        by_no = {t["index"]: (t, v) for t, v in failures}

        def _rejudge(no):
            t = by_no.get(no, ({}, {}))[0]

            def call():
                return self._verify_target(client, t, theme, f"{no}.png", **self._style_check_kwargs())
            try:
                try:
                    return call()
                except Exception as e:
                    if getattr(e, "reason", "") != "worker_unavailable":
                        raise
                    _time.sleep(20)  # PCワーカーの生存確認が一瞬途切れた時だけ1回やり直す
                    return call()
            except Exception:
                return {"ok": False, "verified": False, "reason": "作り直し後の確認を完了できませんでした（未確認）"}

        with ThreadPoolExecutor(max_workers=3) as ex:
            verdicts = dict(zip(regenerated, ex.map(_rejudge, regenerated)))
        for no in regenerated:
            before = by_no.get(no, ({}, {}))[1]
            v = verdicts[no]
            old_score = before.get("style_score") or 0
            new_score = v.get("style_score")
            backup = backup_dir / f"{no}.png"
            # 点数が読めない時は作り直した方を残す（元は外れと分かっている）。未確認として⚠に回す
            if new_score is not None and new_score <= old_score and backup.exists():
                from image_files import new_version
                with new_version(self.images_dir / f"{no}.png") as tmp:
                    shutil.copyfile(backup, tmp)
                restored += 1
                self._update_row(no, style_fixed=False, verify_issue=True, verify_status="needs_fix",
                                 verify_reason=("作り直しても画風が良くならず元の画像のまま: "
                                                + (self._verdict_reason(before) or "画風"))[:120],
                                 verify_issue_tags=self._verdict_tags(before))
            elif v.get("verified") is not False and v.get("ok") and v.get("style_ok") is not False:
                passed += 1
                self._update_row(no, verify_issue=False, verify_status="pass",
                                 verify_reason="画風を合わせて作り直し済み")
            else:
                self._update_row(no, verify_issue=True,
                                 verify_status="unverified" if v.get("verified") is False else "needs_fix",
                                 verify_reason=("作り直し後も要確認: " + (self._verdict_reason(v) or v.get("reason", "")))[:120],
                                 verify_issue_tags=self._verdict_tags(v))
        self._log("verify",
                  f"画風の作り直し完了: 作り直し {len(regenerated)}/{len(entries)} 枚・再判定で合格 {passed} 枚"
                  + (f"・良くならず元に戻した {restored} 枚" if restored else "")
                  + ("（残りは⚠で確認してください）" if passed < len(entries) else ""))

    LIMB_FIX_ROUNDS = 2
    LIMB_PARALLEL = 2  # 1枚につき判定役2つ＝PCのCLIを4本まで同時に使う

    def _check_limbs(self, results, generation_targets, keys=None):
        """人物イラストの腕・手の崩れ（腕が3本など）を2つのAIで検品し、崩れたものを最大2回作り直す。

        2026-09-27 社長「№12・イラストは腕が3本になっているね。こういうミスがおきないようにしよう」。
        判定と合否の決め方は limb_qa.py（素材レポートの 9/24 の仕組みと同じ）。2回作り直しても崩れて
        いれば ⚠「腕・手の崩れ」で人の確認に回す。判定できなかった画像は作り直さない（費用だけかかる）。
        見終わった絵には limb_checked を残し、再開した時にもう一度見ない（直らなかった絵を、再開のたびに2回ずつ
        描き直していた）。人が直した絵も描き直さない。
        """
        if not self.limb_check or not keys or self._stopped():
            return
        from generator import depicts_recurring_character
        from limb_qa import FIX_HINT, check_limbs

        targets_by_no = {t["index"]: t for t in generation_targets}
        targets = []
        for r in results:
            t = targets_by_no.get(r.get("index"))
            state = self._rows_state.get(r.get("index"), {})
            if not r.get("success") or not t or state.get("limb_checked") or state.get("hand_fixed"):
                continue
            if t.get("type") in ("illustration", "realphoto") or depicts_recurring_character(
                    t.get("prompt", ""), t.get("type", ""), self.style_lock_text):
                targets.append(t)
        if not targets:
            return
        self._log("verify", f"腕・手の検品（Opus 5.6 と GPT-6.3 Astra）: {len(targets)} 枚")
        job_id = self.output_dir.name
        gemini_key, openai_key = keys

        def judge(t):
            path = self.images_dir / f"{t['index']}.png"
            verdict = (check_limbs(path, self.character_ref_path, job_id=job_id)
                       if path.exists() else {"ok": None, "problems": ["画像が無い"]})
            if verdict.get("ok") is None:
                # 判定できない時は例外にして、共通の見直しに「続けて応答しなければ打ち切る」を任せる
                raise RuntimeError("・".join(verdict.get("problems") or [p for j in verdict.get("judges") or [] for p in j.get("problems") or []])
                                   or "判定役が答えない")
            return verdict

        pending = targets
        fixed = set()
        for round_no in range(self.LIMB_FIX_ROUNDS + 1):
            # 以前は全部の判定が終わるまで、止めることも進み具合を見ることもできなかった（長い回で15分ほど）
            verdicts = []
            self._review_all(pending, judge, lambda t, v: verdicts.append((t, v)), label="腕・手の検品", parallel=self.LIMB_PARALLEL)
            verdicts.sort(key=lambda pair: str(pair[0]["index"]).zfill(8))
            failed = [(t, v) for t, v in verdicts if v.get("ok") is False]
            for t, v in verdicts:
                if v.get("ok") is True:
                    self._update_row(t["index"], limb_checked=True, **(dict(
                        verify_issue=False, verify_status="pass", verify_reason="腕・手の崩れを作り直し済み") if t["index"] in fixed else {}))
            if not failed:
                break
            stopped = self._stopped()
            if stopped or round_no == self.LIMB_FIX_ROUNDS:
                for t, v in failed:
                    self._update_row(t["index"], verify_issue=True, verify_status="needs_fix", limb_checked=not stopped,
                                     verify_reason=(("腕・手の崩れ（止めたため描き直していません）: " if stopped else
                                                     "腕・手の崩れ（2回作り直しても直らず・要差し替え）: ")
                                                    + "・".join(v.get("problems") or []))[:120],
                                     verify_issue_tags=["limb_error"])
                self._log("verify", f"腕・手の崩れが直らなかった: №{', '.join(str(t['index']) for t, _ in failed)}（⚠で確認）")
                break
            self._log("verify", f"腕・手の崩れ {len(failed)} 枚を作り直します（{round_no + 1}回目）",
                      "、".join(f"№{t['index']}: {'・'.join(v.get('problems') or [])[:40]}" for t, v in failed[:8]))
            entries = []
            for t, v in failed:
                entry = dict(t)
                entry["prompt"] = (f"{t.get('prompt', '')}\n\nIMPROVE: The previous image had broken anatomy "
                                   f"(reviewer notes in Japanese: {'; '.join(v.get('problems') or [])}). {FIX_HINT}")
                entries.append(entry)
                self._update_row(t["index"], status="generating")
            for provider, group in self._group_by_provider(entries):
                run_parallel_generation(
                    prompts=group, output_dir=self.images_dir, provider=provider,
                    channel_id=self.channel_id,
                    gemini_api_key=gemini_key, openai_api_key=openai_key,
                    openai_quality=self.openai_quality, openai_model=self.openai_model, **self._gemini_options(),
                    concurrency=2, style_preset=self.style_preset,
                    reference_image_path=self.character_ref_path,
                    style_lock_text=self.style_lock_text,
                )
            for t, _ in failed:
                self._update_row(t["index"], status="ok", filename=f"{t['index']}.png")
                fixed.add(t["index"])
            pending = [t for t, _ in failed]

    def _write_source_pack(self, title, chapters, rows, source_videos, web_infos):
        """制作資料パック（sources.html / sources.md）を書き出す。

        章ごとに「元ネタ・参考動画」「一次資料・記事（採用写真の出典＋未採用候補）」
        「採用した実写・Web写真」をまとめ、編集者が“この資料だけで”裏取り・素材差し替え・
        演出参考までできる形にする。
        """
        import html as _html

        by_ch_rows: dict = {}
        for r in rows:
            ci = r.get("chapter_index")
            if ci is None:
                continue
            by_ch_rows.setdefault(ci, []).append(r)
        info_by_no: dict = {}
        for it in web_infos:
            no = it.get("no")
            if no is not None and no not in info_by_no:
                info_by_no[no] = it

        _MT_LABEL = {"scene": "場面", "person": "人物", "document": "資料", "data": "データ"}

        md: list = [f"# 制作資料パック: {title}",
                    "",
                    f"生成: {datetime.now().strftime('%Y-%m-%d %H:%M')} / 素材スタジオ",
                    "",
                    "元ネタ動画は裏取り・演出参考用です（動画内への転用は権利確認のうえで）。",
                    ""]
        hsec: list = []

        for ci, ch in enumerate(chapters):
            ch_title = ch.get("title", f"第{ci + 1}章")
            ch_rows = by_ch_rows.get(ci, [])
            vids = source_videos.get(ci, []) or []
            web_rows = [r for r in ch_rows if r.get("web_source_url")]
            if not vids and not web_rows:
                continue

            md.append(f"## {ch_title}")
            h_items: list = [f"<h2>{_html.escape(ch_title)}</h2>"]

            if vids:
                md.append("")
                md.append("### 🎬 元ネタ・参考動画")
                h_items.append("<h3>🎬 元ネタ・参考動画</h3><ul>")
                for v in vids:
                    mark = "" if v.get("verified") else "（URL要確認）"
                    md.append(f"- [{v.get('title') or v['url']}]({v['url']}) — {v.get('reason', '')}{mark}")
                    h_items.append(
                        f"<li><a href='{_html.escape(v['url'])}' target='_blank' rel='noopener'>"
                        f"{_html.escape(v.get('title') or v['url'])}</a>"
                        f" <span class='reason'>{_html.escape(v.get('reason', ''))}{mark}</span></li>")
                h_items.append("</ul>")

            if web_rows:
                md.append("")
                md.append("### 📄 一次資料・記事と採用写真")
                h_items.append("<h3>📄 一次資料・記事と採用写真</h3><ul>")
                for r in web_rows:
                    no = r.get("no")
                    src = r.get("web_source_url", "")
                    stitle = r.get("web_source_title") or src
                    mt = _MT_LABEL.get(r.get("web_material_type", ""), "")
                    mt_tag = f"［{mt}］" if mt else ""
                    photo = r.get("web_local_file") or ""
                    photo_note = f" / 採用写真: images/{photo}" if photo else ""
                    sent = (r.get("sentence") or "")[:40]
                    md.append(f"- №{no} {mt_tag}[{stitle}]({src}) — 「{sent}」{photo_note}")
                    img_html = (f"<img src='images/{_html.escape(photo)}' loading='lazy'>" if photo else "")
                    h_items.append(
                        f"<li>{img_html}<div><b>№{no}</b> {mt_tag}"
                        f"<a href='{_html.escape(src)}' target='_blank' rel='noopener'>{_html.escape(stitle)}</a>"
                        f"<div class='sent'>「{_html.escape(sent)}」{_html.escape(photo_note)}</div>")
                    # 未採用候補（差し替え用の控え）
                    cands = [c for c in (r.get("web_candidates") or []) if c.get("url") and c.get("url") != src][:3]
                    if cands:
                        md.append(f"  - 差し替え候補: " + " / ".join(f"[{c.get('title') or c['url']}]({c['url']})" for c in cands))
                        h_items.append("<div class='cands'>差し替え候補: " + " / ".join(
                            f"<a href='{_html.escape(c['url'])}' target='_blank' rel='noopener'>{_html.escape(c.get('title') or c['url'])}</a>"
                            for c in cands) + "</div>")
                    h_items.append("</div></li>")
                h_items.append("</ul>")

            md.append("")
            hsec.append("\n".join(h_items))

        (self.output_dir / "sources.md").write_text("\n".join(md), encoding="utf-8")

        html_doc = f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<title>制作資料パック - {_html.escape(title)}</title>
<style>
body{{font-family:'Hiragino Sans','Noto Sans JP',sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#1f2937;background:#fafaf8}}
h1{{font-size:22px;border-bottom:3px solid #0f766e;padding-bottom:8px}}
h2{{font-size:18px;margin-top:28px;background:#0f766e;color:#fff;padding:6px 12px;border-radius:8px}}
h3{{font-size:14px;margin:14px 0 6px;color:#0f766e}}
ul{{list-style:none;padding:0;margin:0}}
li{{display:flex;gap:10px;align-items:flex-start;padding:8px;border-bottom:1px solid #e5e7eb}}
li img{{width:120px;height:68px;object-fit:cover;border-radius:6px;flex-shrink:0}}
a{{color:#0e7490;text-decoration:none}} a:hover{{text-decoration:underline}}
.sent{{color:#6b7280;font-size:12px;margin-top:2px}}
.cands{{color:#9333ea;font-size:11px;margin-top:2px}}
.reason{{color:#6b7280;font-size:12px}}
.note{{color:#92400e;background:#fef3c7;padding:8px 12px;border-radius:8px;font-size:12px}}
</style></head><body>
<h1>📚 制作資料パック: {_html.escape(title)}</h1>
<p class="note">元ネタ動画は裏取り・演出参考用です（動画内への転用は権利確認のうえで）。
写真の差し替えは進捗ページの「🖼候補」からワンクリックでできます。</p>
{''.join(hsec)}
<p style="color:#9ca3af;font-size:11px;margin-top:24px">生成: {datetime.now().strftime('%Y-%m-%d %H:%M')} / 素材スタジオ</p>
</body></html>"""
        (self.output_dir / "sources.html").write_text(html_doc, encoding="utf-8")

    def _write_csv(self, path: Path, rows: list):
        """CSV を書き出す（スプレッドシートと同構造）"""
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            # v3: ビート/推定開始/エンジン/重要度/表示/ライセンス/クレジット 列を追加
            w.writerow(["章", "ブロック", "センテンス", "№", "ビート", "推定開始", "ソース",
                        "エンジン", "重要度", "表示", "検品", "画像", "URL", "URL種別", "ライセンス", "クレジット"])
            _disp = {"image": "画像", "hold": "継続", "none": "なし"}
            for r in rows:
                block_text = ""
                if r.get("sentence_index") == 0:
                    block_text = r.get("block_text", "")
                chapter = ""
                if r.get("block_index") == 0 and r.get("sentence_index") == 0:
                    chapter = r.get("chapter_title", "")
                route_label = self.ROUTE_LABELS.get(r.get("route", ""), r.get("route", ""))
                beat = r.get("beat_id")
                disp_label = _disp.get(r.get("display", ""), "")
                if not disp_label and r.get("filename"):
                    disp_label = "画像"  # v2(beat_mode無し)でも画像があれば「画像」
                w.writerow([
                    chapter,
                    block_text,
                    r.get("sentence", ""),
                    r.get("no", ""),
                    "" if beat is None else beat,
                    r.get("est_start", "") or "",
                    route_label,
                    r.get("engine", "") or "",
                    r.get("importance", "") or "",
                    disp_label,
                    ("⚠ " + (r.get("verify_reason") or "要確認")) if r.get("verify_issue") else "",
                    r.get("filename", "") or "",
                    r.get("web_source_url", "") or r.get("commons_page_url", "") or "",
                    r.get("web_source_type", "") or "",
                    r.get("license", "") or "",
                    r.get("attribution", "") or "",
                ])
