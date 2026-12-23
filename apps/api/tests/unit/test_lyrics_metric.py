"""The lyric accuracy measurement (D-143): word error rate of a Whisper transcript against the
intended lyrics, or character error rate for scripts written without spaces."""

from __future__ import annotations

import pytest

from omu.lyrics_metric import intended_lyrics, lyric_error


def test_a_perfect_transcript_scores_zero() -> None:
    err = lyric_error(
        "[Verse]\nStreetlights flicker on the highway home",
        "streetlights flicker on the highway home.",
    )
    assert err is not None
    assert (err.rate, err.unit, err.reference_length) == (0.0, "word", 6)


def test_substitutions_deletions_and_insertions_count() -> None:
    # 6 reference words: "flicker"->"flickering" (1 sub), "the" dropped (1 del), "now" added (1 ins)
    err = lyric_error(
        "Streetlights flicker on the highway home", "streetlights flickering on highway home now"
    )
    assert err is not None and err.rate == pytest.approx(3 / 6, abs=1e-3)


def test_case_punctuation_tags_and_arabic_vowel_marks_are_ignored() -> None:
    err = lyric_error("[Chorus]\nآه يا الزين رجعي ليا", "آهْ يَا الزِّين، رجعي ليا")  # noqa: RUF001
    assert err is not None and err.rate == 0.0 and err.unit == "word"


def test_scripts_without_spaces_use_characters() -> None:
    err = lyric_error("我爱你中国", "我爱你中")
    assert err is not None
    assert (err.unit, err.reference_length) == ("character", 5)
    assert err.rate == pytest.approx(1 / 5)


def test_nothing_to_compare_gives_no_measurement() -> None:
    assert lyric_error(None, "la la") is None
    assert lyric_error("[Instrumental]", "la la") is None
    assert lyric_error("words here", None) is None


def test_an_empty_transcript_misses_every_word() -> None:
    err = lyric_error("one two three", "")
    assert err is not None and err.rate == 1.0


def test_intended_lyrics_come_from_the_plan_else_the_users_text() -> None:
    sections = [{"lyrics": "a b"}, {"lyrics": None}, {"lyrics": "c"}]
    assert intended_lyrics(sections, "user text") == "a b\nc"
    assert intended_lyrics([{"lyrics": None}], "user text") == "user text"
    assert intended_lyrics([], None) is None
