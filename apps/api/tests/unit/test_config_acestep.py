"""The ACE-Step settings of D-142 to D-143 are off by default, so nothing changes until the owner
turns one on; and they reach the music provider."""

from __future__ import annotations

from omu.providers.gpu import AceStepMusicGenerator
from omu.providers.registry import build_providers
from tests.unit.test_config import make


def test_every_new_setting_is_off_by_default() -> None:
    s = make()
    assert s.acestep_cot_caption is None and s.acestep_cot_language is None
    assert s.acestep_send_time_signature is False
    assert s.acestep_strip_arabic_diacritics is False
    assert s.critic_pass_mark is None


def test_the_settings_reach_the_ace_step_provider() -> None:
    s = make(
        music_provider="ace_step",
        ace_step_base_url="https://pod-8000.proxy.runpod.net",
        ace_step_api_key="k" * 40,
        acestep_cot_caption=False,
        acestep_cot_language=False,
        acestep_send_time_signature=True,
        acestep_strip_arabic_diacritics=True,
    )
    music = build_providers(s).music
    assert isinstance(music, AceStepMusicGenerator)
    assert (music.cot_caption, music.cot_language) == (False, False)
    assert music.send_time_signature and music.strip_arabic_diacritics


def test_the_env_example_documents_them() -> None:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[4] / ".env.example").read_text(encoding="utf-8")
    for name in (
        "ACESTEP_COT_CAPTION=",
        "ACESTEP_COT_LANGUAGE=",
        "ACESTEP_SEND_TIME_SIGNATURE=false",
        "ACESTEP_STRIP_ARABIC_DIACRITICS=false",
        "CRITIC_PASS_MARK=",
    ):
        assert name in text, name


def test_the_model_named_is_the_one_the_pod_loads() -> None:
    """S1 2026-12-12: the pod loaded acestep-v15-turbo (2B) while every label said xl-turbo. The
    default, and the line .env.example gives, are now the model that runs (D-168)."""
    from pathlib import Path

    assert make().acestep_dit_model == "acestep-v15-turbo"
    text = (Path(__file__).resolve().parents[4] / ".env.example").read_text(encoding="utf-8")
    assert (
        "ACESTEP_DIT_MODEL=acestep-v15-turbo\n" in text
        or "ACESTEP_DIT_MODEL=acestep-v15-turbo " in text
    )
    assert "ACESTEP_DIT_MODEL=acestep-v15-xl-turbo" not in text
