"""Offline checks used both by GitHub CI and Render before every replacement."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

TESTS = ["production_history", "material_vault", "material_space", "migration_entry", "deploy_guard", "auth_json", "block_download",
         "recent_jobs", "key_attribution", "resume", "job_recovery",
         # 2026-09-25 世界観ロック（カラクリ経済学の画風統一）: 渡し忘れ・判定の読み違いを本番前に止める
         "style_lock", "style_check", "flag_check", "upload_ui", "materials", "generation_queue",
         "compare", "scene_fix", "web_pick", "regenerate_chart", "source_pack", "otona_pilot", "otona_styles", "suasi_poses",
         # Cloudflare の証明を毎回要求し、旧入口・旧セッションの迂回を拒否
         "cloudflare_access",
         # 2026-10-14 時間のかかる4つの操作を「受け付け → 問い合わせ」で（新しい入口は応答を約100秒しか待たない）
         "studio_operations", "entry_recovery", "pressure_resume", "resume_coverage",
         # 2026-10-14 地名が出るだけで地図にしない（図解スタジオと同じ判断）
         "map_fit",
         # 2026-10-14 章の先頭・素材なしの後で、存在しない画像を継続しない
         "allocator", "non_image_rows", "image_memory", "memory_watch", "image_transport", "image_files",
         "result_boundaries", "safe_images", "material_review", "material_comments",
         "openai_image_model", "material_visibility",
         # 2026-11-15 先生の見本を複数枚に・手直しでも見本を渡す（ずれたイラストを防ぐ）
         "character_refs",
         # 2026-11-15 手直しで前の手直しの背景が場面の色へ戻らない
         "keep_source_background",
         # 2026-11-19 手直しは依頼だけを元画像に当てる・章題の印の行は画像の対象にしない（さゆみさんの①②）
         "instruction_edit", "chapter_headings",
         # 2026-11-20 画像1枚ごとの「編集への指示」（指示と出典URL）をスプシ・CSV・ZIPへ（さゆみさんの③）
         "edit_notes", "material_regions", "material_photo", "russia_materials", "russia_image_sequence", "russia_full_photo",
         # 2026-12-09 三者MTG：別の場面の画像を使う・数と単位を1行で同じ色に
         "material_reuse", "renderer_bignum", "zukai_style", "extra_instructions", "material_diagram", "material_web_photo",
         "channel_diagrams",
         # 2026-12-23 止まらないための動き：再起動の後の自動の続き・一時的な失敗の描き直し・空き容量・押し直し・二人の同時作業
         "keep_going_20261223", "progress_20261223", "redo_and_reasons_20261223", "safe_start_20261223", "variant_help_20261223",
         # 2026-12-24 止めた回の続き・後始末・写真探しが、人の直しと記録を壊さない
         "stop_and_resume", "resume_keeps_work_20261224",
         # 2026-12-24 公開から30日の片付けは、名指しされた回の作った絵だけを消す
         "release_cleanup",
         # 2026-12-24 ロシアの図解を図解スタジオと同じ作り方で：写しが元と同じ・描く・直す・書き出す
         "zukai_port", "russia_diagram",
         # 2026-12-24 カラクリの実写風は、本物の写真が無い時だけ
         "realphoto_after_photo", "commons_photo_check",
         # 2026-12-24 カラクリの最初の絵：描く前に決める・どの場面にも付ける
         "scene_plan", "scene_plan_redo",
         # 2027-01-01 最初の絵をそのまま使えた割合：手で数えた数と同じ・変わった回だけ読み直す
         "first_use"]

if __name__ == "__main__":
    # Build containers cannot mount /data. Tests must never inherit production
    # credentials or use production storage, even when invoked from Render.
    environment = {k: v for k, v in os.environ.items()
                   if not k.endswith(("_KEY", "_TOKEN", "_PASSWORD", "_HOOK"))
                   and not k.startswith("CF_ACCESS_")
                   and k not in {"SUPABASE_URL", "DATA_DIR", "RENDER_SERVICE_ID"}}
    with tempfile.TemporaryDirectory(prefix="sentence-checks-") as root:
        environment.update(DATA_DIR=root, SECRET_KEY="offline-tests-only", APP_PASSWORD="offline-tests-only")
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                 *[f"tests/test_{name}.py" for name in TESTS]], env=environment,
                                cwd=Path(__file__).resolve().parent.parent,
                                timeout=1800)  # 試験が終わらない時も、反映を黙って待たせない
    raise SystemExit(result.returncode)
