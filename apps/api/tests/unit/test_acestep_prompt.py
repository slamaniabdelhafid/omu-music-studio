"""What OMU sends ACE-Step as lyrics and caption (D-142): standard section tags, a caption without
tempo/key/metre words, the time signature as ACE-Step's own field, and the optional Arabic
normaliser. The dialect case is the real DeepSeek blueprint from the 2026-10-18 evaluation."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from omu.pipeline.rules import caption_bpm_conflicts, strip_tempo_key_tags, tempo_key_problems
from omu.pipeline.schemas import Blueprint
from omu.providers.acestep_prompt import (
    STANDARD_TAGS,
    acestep_lyrics,
    section_tag,
    strip_arabic_diacritics,
    time_signature_param,
)

ARABIC = json.loads(
    (Path(__file__).parent / "fixtures" / "arabic_eval_run1.json").read_text(encoding="utf-8")
)
BLUEPRINT = Blueprint.model_validate(ARABIC["blueprint"])
TAG = re.compile(r"^\[([^\]]+)\]$")


def _tags(text: str) -> list[str]:
    return [m.group(1) for line in text.splitlines() if (m := TAG.match(line.strip()))]


def test_the_real_arabic_blueprint_gets_only_standard_tags() -> None:
    text = acestep_lyrics([s.model_dump() for s in BLUEPRINT.sections], None)
    tags = _tags(text)
    assert tags == ["Intro", "Verse", "Chorus", "Verse", "Chorus", "Bridge", "Chorus"]
    for tag in tags:
        assert tag.split(" - ")[0] in STANDARD_TAGS
    # The blueprint's free-form names never become tags.
    for name in ("Mandole solo bridge", "Final chorus + outro", "Intro (mandole hook)", "Verse 1"):
        assert f"[{name}]" not in text


def test_the_users_lyrics_reach_ace_step_verbatim() -> None:
    text = acestep_lyrics([s.model_dump() for s in BLUEPRINT.sections], None)
    for section in BLUEPRINT.sections:
        if section.lyrics:
            assert section.lyrics in text  # Arabic script untouched, line breaks kept
    user_lines = [
        ln for ln in ARABIC["input"]["lyrics"].splitlines() if ln and not ln.startswith("[")
    ]
    assert all(ln in text for ln in user_lines)


@pytest.mark.parametrize(
    ("kind", "name", "has_lyrics", "expected"),
    [
        ("intro", "Intro (mandole hook)", False, "Intro"),
        ("verse", "Verse 2", True, "Verse"),
        ("pre_chorus", "Build", True, "Pre-Chorus"),
        ("pre-chorus", "Lift", True, "Pre-Chorus"),
        ("chorus", "Final chorus + outro", True, "Chorus"),
        ("bridge", "Mandole solo bridge", False, "Bridge"),
        ("outro", "Fade", False, "Outro"),
        ("drop", "Drop", False, "Instrumental - drop"),
        ("drop", "Drop", True, "Chorus - drop"),
        ("breakdown", "Breakdown", False, "Instrumental - breakdown"),
        ("breakdown", "Breakdown", True, "Bridge - breakdown"),
        ("solo", "Guitar solo", False, "Instrumental - solo"),
        ("instrumental", "Interlude", False, "Instrumental"),
        ("hook", "Hook", True, "Chorus"),
        ("", "Final chorus", True, "Chorus"),  # no kind: the name's keyword decides
        ("weird", "Something", True, "Verse"),  # unknown, with lyrics
        ("weird", "Something", False, "Instrumental"),  # unknown, without
    ],
)
def test_section_kinds_map_to_standard_tags(
    kind: str, name: str, has_lyrics: bool, expected: str
) -> None:
    assert section_tag(kind, name, has_lyrics=has_lyrics) == expected


def test_a_song_without_any_lyrics_stays_instrumental() -> None:
    sections = [{"name": "A", "kind": "intro"}, {"name": "B", "kind": "drop"}]
    assert acestep_lyrics(sections, None) == "[Instrumental]"
    assert acestep_lyrics([], "[Verse]\nla la") == "[Verse]\nla la"  # no plan: the user's text


@pytest.mark.parametrize(
    ("tags", "clean"),
    [
        (["Moroccan chaabi", "mandole", "warm"], ["Moroccan chaabi", "mandole", "warm"]),
        (["trap", "140 bpm", "dark"], ["trap", "dark"]),
        (["lo-fi", "90BPM", "808 bass"], ["lo-fi", "808 bass"]),
        (["salsa in A minor", "piano"], ["salsa", "piano"]),
        (["C# major", "bright"], ["bright"]),
        (["Em", "4/4", "waltz in 3/4 time"], ["waltz"]),
        (["2000s alt-rock", "fast tempo 128 bpm"], ["2000s alt-rock", "fast tempo"]),
    ],
)
def test_tempo_key_and_metre_words_leave_the_caption(tags: list[str], clean: list[str]) -> None:
    cleaned, removed = strip_tempo_key_tags(tags)
    assert cleaned == clean
    assert bool(removed) == (tags != clean)


def test_the_real_arabic_tags_are_already_clean() -> None:
    assert tempo_key_problems(BLUEPRINT) == []
    assert strip_tempo_key_tags(BLUEPRINT.style_tags) == (BLUEPRINT.style_tags, [])


def test_a_caption_that_contradicts_the_bpm_is_reported() -> None:
    assert caption_bpm_conflicts(["trap", "140 bpm"], 106) == ["the style tags say 140 bpm"]
    assert caption_bpm_conflicts(["trap", "106 bpm"], 106) == []
    assert caption_bpm_conflicts(["212 bpm"], 106) == []  # double time: the same feel
    assert caption_bpm_conflicts(["mandole"], 106) == []


def test_the_blueprint_rule_names_the_words_for_a_correction_turn() -> None:
    bp = BLUEPRINT.model_copy(update={"style_tags": ["trap", "140 bpm", "in F minor"]})
    [problem] = tempo_key_problems(bp)
    assert "140 bpm" in problem and "in F minor" in problem


@pytest.mark.parametrize(
    ("given", "sent"),
    [("4/4", "4"), ("3/4", "3"), ("6/8", "6"), ("2/4", "2"), ("7/8", "4"), ("", "4"), (None, "4")],
)
def test_the_time_signature_is_sent_as_ace_steps_numerator(given: str | None, sent: str) -> None:
    # ACE-Step at the pinned commit accepts 2, 3, 4 or 6
    # (acestep/constants.py VALID_TIME_SIGNATURES).
    assert time_signature_param(given) == sent


def test_the_arabic_normaliser_strips_only_the_vowel_marks() -> None:
    vocalised = "كُنْتِي فْبَالِي مِنْ نْهَارْ شُفْتَكْ"
    assert strip_arabic_diacritics(vocalised) == "كنتي فبالي من نهار شفتك"
    assert strip_arabic_diacritics("[Verse]\nla la, ça va") == "[Verse]\nla la, ça va"


def test_tag_lines_inside_a_sections_lyrics_are_replaced_by_the_standard_tag() -> None:
    """The real alt-rock blueprint of 2026-10-18 kept the user's own tags inside the lyrics."""
    sections = [
        {
            "name": "Verse 1",
            "kind": "verse",
            "lyrics": "[Verse 1]\nStreetlights flicker on the highway home",
        },
        {"name": "Bridge / Instrumental Break", "kind": "bridge", "lyrics": None},
        {
            "name": "Final Chorus",
            "kind": "chorus",
            "lyrics": "[Chorus]\nWe were burning, burning bright",
        },
    ]
    assert acestep_lyrics(sections, None) == (
        "[Verse]\nStreetlights flicker on the highway home\n\n"
        "[Bridge]\n\n"
        "[Chorus]\nWe were burning, burning bright"
    )
