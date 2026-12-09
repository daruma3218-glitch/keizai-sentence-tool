"""Nano Banana の考える量・大きさ（2026-12-09）：選んだ時だけ送り、選ばなければ従来どおり何も足さない。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import generator


def test_nothing_chosen_keeps_old_request():
    assert generator._gemini_config_extras() == {}
    assert generator.gemini_options("", "") == {}
    assert generator.gemini_options_label("", "") == ""


def test_region_edit_still_sends_only_aspect_ratio():
    extras = generator._gemini_config_extras(region_edit=True)
    assert set(extras) == {"image_config"}
    assert extras["image_config"].aspect_ratio == "16:9"
    assert extras["image_config"].image_size is None


def test_high_and_2k_are_sent_with_16_9():
    extras = generator._gemini_config_extras(thinking_level="high", image_size="2k")
    assert extras["image_config"].aspect_ratio == "16:9"
    assert extras["image_config"].image_size == "2K"
    assert str(extras["thinking_config"].thinking_level.value) == "HIGH"
    assert generator.gemini_options("high", "2k") == {"gemini_thinking_level": "HIGH", "gemini_image_size": "2K"}
    assert generator.gemini_options_label("HIGH", "2K") == "考える量 HIGH・2K"


def test_unknown_values_are_dropped():
    assert generator.gemini_options("ULTRA", "16K") == {}
    assert generator._gemini_config_extras(thinking_level="xhigh", image_size="8K") == {}


def test_options_reach_the_gemini_call(tmp_path, monkeypatch):
    seen = {}

    def fake_consume(client, save_response, *, defer_body=False, **kwargs):
        seen.update(kwargs)
        return True, ""

    monkeypatch.setattr(generator, "consume_gemini_image", fake_consume)
    ok, _ = generator._sync_generate_image_gemini(object(), "scene", tmp_path / "a.png",
                                                  thinking_level="HIGH", image_size="2K")
    assert ok
    config = seen["config"]
    assert config.image_config.image_size == "2K"
    assert str(config.thinking_config.thinking_level.value) == "HIGH"


def test_parallel_generator_keeps_choices(monkeypatch):
    calls = {}

    def fake_sync(client, prompt, output_path, model, **kwargs):
        calls.update(kwargs)
        return True, ""

    monkeypatch.setattr(generator, "_sync_generate_image_gemini", fake_sync)
    gen = generator.ParallelImageGenerator(provider=generator.PROVIDER_NANOBANANA, gemini_api_key="x",
                                           gemini_thinking_level="HIGH", gemini_image_size="2K")
    gen._dispatch_sync_generate("scene", Path("unused.png"))
    assert calls["thinking_level"] == "HIGH" and calls["image_size"] == "2K"

    calls.clear()
    plain = generator.ParallelImageGenerator(provider=generator.PROVIDER_NANOBANANA, gemini_api_key="x")
    plain._dispatch_sync_generate("scene", Path("unused.png"))
    assert "thinking_level" not in calls and "image_size" not in calls


def test_high_or_2k_waits_longer_only_when_chosen():
    assert generator.gemini_timeouts() == (generator.API_TIMEOUT_SEC, generator.PER_IMAGE_HARD_TIMEOUT)
    api, hard = generator.gemini_timeouts("HIGH", "")
    assert api >= 150 and hard > api
    assert generator.gemini_timeouts("", "2K") == (api, hard)
    plain = generator.ParallelImageGenerator(provider=generator.PROVIDER_NANOBANANA, gemini_api_key="x")
    assert (plain.api_timeout_sec, plain.hard_timeout_sec) == (generator.API_TIMEOUT_SEC, generator.PER_IMAGE_HARD_TIMEOUT)
    slow = generator.ParallelImageGenerator(provider=generator.PROVIDER_NANOBANANA, gemini_api_key="x",
                                            gemini_thinking_level="HIGH", gemini_image_size="2K")
    assert (slow.api_timeout_sec, slow.hard_timeout_sec) == (api, hard)
