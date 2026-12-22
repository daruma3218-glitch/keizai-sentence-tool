"""「1場面を手直し」でも先生の見本を渡す（2026-12-22 社長「顔が少し変わったようですが」）。

画面の受付から画像AIへ渡す直前までを、本物のチャンネル設定で通して確かめる（画像AIは呼ばない）。
- 新規：先生の場面は見本4枚、先生の出ない場面は画風の見本1枚、実写と見本の無いチャンネルは無し
- 元画像つき・再修正：先生を描く依頼の時だけ「元画像＋見本4枚」、ほかは元画像だけ（一般の人を先生にしない）
"""
import io
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as appmod  # noqa: E402
import generator  # noqa: E402
from character_refs import load_reference_set  # noqa: E402

PRIMARY = appmod.PROJECT_ROOT / "references" / "keizai_professor.png"
SAMPLES = [(PRIMARY.read_bytes(), "image/png")] + load_reference_set(PRIMARY)
TEACHER = "新居先生が値札を指して説明します。"
PLAIN = "ソーセージの値段は四年で上がりました。"


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(appmod, "APP_PASSWORD", "")
    monkeypatch.setattr(appmod, "resolve_channel_keys",
                        lambda channel: {"gemini": "g", "openai": "test-only", "anthropic": ""})
    calls = []
    fail_edits = []

    def dispatch(self, prompt, path, use_reference=False, override=None, mime=None, **kwargs):
        calls.append({"prompt": prompt, "refs": override if override is not None
                      else (self.reference_bytes if use_reference else None)})
        if fail_edits and self.edit_reference_bytes:
            return False, "edit unavailable"
        Image.new("RGB", (32, 18), (220, 225, 232)).save(path)
        return True, ""

    monkeypatch.setattr(generator.ParallelImageGenerator, "_dispatch_sync_generate", dispatch)
    client = appmod.app.test_client()

    def make(sentence, extra="", source=None, channel="keizai", route="illustration"):
        calls.clear()
        data = {"channel_id": channel, "route": route, "variant_count": "1", "provider": "gpt-image",
                "sentence": sentence, "extra_instruction": extra}
        if source:
            data["reference_image"] = (io.BytesIO(source), "source.png")
        body = client.post("/api/scene-fix", data=data, content_type="multipart/form-data").get_json()
        assert body["ok"] and body["variants"][0]["ok"], body
        return body

    def revise(job_id, instruction):
        calls.clear()
        body = client.post(f"/api/scene-fix/{job_id}/revise", data={"index": "1", "instruction": instruction}).get_json()
        assert body["ok"], body

    return type("Studio", (), {"make": staticmethod(make), "revise": staticmethod(revise),
                               "calls": calls, "fail_edits": fail_edits})


@pytest.fixture
def source_png():
    bio = io.BytesIO()
    Image.new("RGB", (320, 180), (10, 20, 30)).save(bio, format="PNG")
    return bio.getvalue()


@pytest.mark.parametrize("route, lock", [("illustration", generator._CHARACTER_LOCK_INSTRUCTION),
                                         ("diagram", generator._CHARACTER_LOCK_IN_DIAGRAM)],
                         ids=["illustration", "diagram"])
def test_new_professor_scene_gets_every_sample(studio, route, lock):
    studio.make(TEACHER, route=route)
    assert studio.calls[0]["refs"] == SAMPLES and len(SAMPLES) == 4
    assert studio.calls[0]["prompt"].startswith(lock)


def test_new_scene_without_professor_gets_the_style_sample_only(studio):
    studio.make(PLAIN, route="diagram")
    assert studio.calls[0]["refs"] == PRIMARY.read_bytes()
    assert studio.calls[0]["prompt"].startswith(generator._STYLE_REFERENCE_INSTRUCTION)


@pytest.mark.parametrize("channel, route", [("keizai", "realphoto"), ("roshia", "diagram"), ("default", "illustration")])
def test_photos_and_channels_without_a_professor_are_unchanged(studio, channel, route):
    studio.make(TEACHER, channel=channel, route=route)
    assert studio.calls[0]["refs"] is None


@pytest.mark.parametrize("sentence, extra", [(TEACHER, ""), (PLAIN, "右側に新居先生を足して")])
def test_attached_image_with_professor_request_adds_samples_after_the_source(studio, source_png, sentence, extra):
    studio.make(sentence, extra, source=source_png)
    refs = studio.calls[0]["refs"]
    assert refs[0][0] == source_png and refs[1:] == SAMPLES
    assert generator._EDIT_CHARACTER_REFERENCE_INSTRUCTION in studio.calls[0]["prompt"]


@pytest.mark.parametrize("sentence, extra", [(PLAIN, "矢印を太く"), (TEACHER, "先生を消して"),
                                             (TEACHER, "先生ではなく会社員に")])
def test_attached_image_for_other_requests_stays_alone(studio, source_png, sentence, extra):
    studio.make(sentence, extra, source=source_png)
    assert studio.calls[0]["refs"] == source_png
    assert "reference image shows" not in studio.calls[0]["prompt"]


def test_retry_without_the_attached_image_still_uses_the_samples(studio, source_png):
    studio.fail_edits.append(True)
    studio.make(TEACHER, "先生を消して", source=source_png)
    assert studio.calls[0]["refs"] == source_png
    assert studio.calls[-1]["refs"] == SAMPLES


def test_revision_adds_samples_only_when_the_professor_is_corrected(studio):
    job = studio.make(TEACHER)["job_id"]
    studio.revise(job, "矢印の色を緑に")
    assert isinstance(studio.calls[0]["refs"], bytes)
    studio.revise(job, "会社員の男性の目を丸く")
    assert isinstance(studio.calls[0]["refs"], bytes)
    studio.revise(job, "新居先生の顔を見本どおりに")
    assert studio.calls[0]["refs"][1:] == SAMPLES


def test_photo_revision_never_gets_the_professor(studio):
    job = studio.make(PLAIN, route="realphoto")["job_id"]
    studio.revise(job, "新居先生を足して")
    assert isinstance(studio.calls[0]["refs"], bytes)
