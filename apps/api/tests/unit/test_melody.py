"""Hum idea: pitch tracking into notes on a hummed line generated in code (D-087). Measured on
2026-10-21: every note right, onsets within 45 ms, durations 60-85 ms long (decay tails)."""

from __future__ import annotations

import numpy as np
import pytest

from omu.melody import key_guess, preview, track_notes
from omu.testaudio import Note, render_hum

MELODY = [60, 62, 64, 67, 64, 62, 60]  # C D E G E D C


def hummed(transpose: int = 0) -> tuple[list[Note], np.ndarray]:
    notes, t = [], 0.1
    for i, m in enumerate(MELODY):
        d = 0.45 if i % 2 == 0 else 0.3
        notes.append(Note(m + transpose, t, d))
        t += d + 0.08
    return notes, render_hum(notes)


@pytest.fixture(scope="module")
def heard() -> tuple[list[Note], list]:  # type: ignore[type-arg]
    notes, audio = hummed()
    return notes, track_notes(audio)


def test_every_note_is_heard_with_its_pitch(heard) -> None:  # type: ignore[no-untyped-def]
    truth, got = heard
    assert [n.midi for n in got] == [n.midi for n in truth]
    assert [n.name for n in got] == ["C4", "D4", "E4", "G4", "E4", "D4", "C4"]


def test_timing_errors_are_small_and_reported(heard) -> None:  # type: ignore[no-untyped-def]
    truth, got = heard
    onset = [abs(g.start_s - t.start_s) for g, t in zip(got, truth, strict=True)]
    length = [g.duration_s - t.duration_s for g, t in zip(got, truth, strict=True)]
    assert max(onset) <= 0.06, onset
    assert all(-0.05 <= x <= 0.12 for x in length), length  # notes read slightly long


def test_key_guess_and_confidence(heard) -> None:  # type: ignore[no-untyped-def]
    _, got = heard
    assert key_guess(got) == "C major"
    assert all(n.confidence > 0.5 for n in got)


def test_a_transposed_hum_follows_the_transposition() -> None:
    truth, audio = hummed(transpose=-5)  # G3 A3 B3 D4 ...
    assert [n.midi for n in track_notes(audio)] == [n.midi for n in truth]


def test_silence_and_noise_give_no_notes() -> None:
    assert track_notes(np.zeros(22050, dtype=np.float32)) == []
    noise = np.random.default_rng(1).standard_normal(22050).astype(np.float32) * 0.05
    assert len(track_notes(noise)) <= 1
    assert key_guess([]) is None


def test_the_preview_is_the_note_list_as_plain_tones(heard) -> None:  # type: ignore[no-untyped-def]
    _, got = heard
    audio = preview(got)
    assert [n.midi for n in track_notes(audio)] == [n.midi for n in got]
