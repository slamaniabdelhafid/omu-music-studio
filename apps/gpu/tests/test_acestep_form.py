"""The form omu-gpu posts to ACE-Step's /release_task (field names as at the pinned commit
ca1e85f: acestep/api/http/release_task_param_parser.py and release_task_models.py)."""

from __future__ import annotations

from omu_gpu.backends import acestep_form

BASE = {"caption": "chaabi-pop", "lyrics": "[Verse]\nla", "duration_s": 150, "seed": 7}


def test_the_existing_fields_are_unchanged() -> None:
    form = acestep_form(BASE | {"bpm": 106, "key": "C minor"}, default_model="acestep-v15-xl-turbo")
    assert form["prompt"] == "chaabi-pop" and form["lyrics"] == "[Verse]\nla"
    assert (form["audio_duration"], form["seed"], form["use_random_seed"]) == ("150", "7", "false")
    assert (form["bpm"], form["key_scale"], form["model"]) == (
        "106",
        "C minor",
        "acestep-v15-xl-turbo",
    )
    assert form["thinking"] == "true" and form["task_type"] == "text2music"


def test_nothing_new_is_sent_unless_asked() -> None:
    form = acestep_form(BASE, default_model="m")
    for name in ("time_signature", "use_cot_caption", "use_cot_language", "vocal_language"):
        assert name not in form


def test_the_time_signature_and_cot_switches_pass_through() -> None:
    form = acestep_form(
        BASE | {"time_signature": "3/4", "use_cot_caption": False, "use_cot_language": True},
        default_model="m",
    )
    assert form["time_signature"] == "3"
    assert (form["use_cot_caption"], form["use_cot_language"]) == ("false", "true")


def test_no_duration_means_ace_steps_auto_length() -> None:
    """D-149: without audio_duration, ACE-Step at ca1e85f sets its auto sentinel (-1) and its LM
    sets the length from the lyrics and structure (api/job_generation_setup.py)."""
    form = acestep_form({"caption": "c", "lyrics": "[Verse]\nla", "seed": 1}, default_model="m")
    assert "audio_duration" not in form
    assert acestep_form(BASE, default_model="m")["audio_duration"] == "150"
