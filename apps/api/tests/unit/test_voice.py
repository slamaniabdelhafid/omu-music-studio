"""The voice-take check (D-094) on audio generated in code: a vocal line on the guide's beats,
shifted by a known amount. Measured on 2026-10-21: offsets exact to the 10 ms frame."""

from __future__ import annotations

import numpy as np
import pytest

from omu.testaudio import Note, Section, SongSpec, render_hum, render_song
from omu.voice import check_take

SR = 22050
SPEC = SongSpec(100, "G", "major", [Section("verse", 8, [1, 5, 6, 4], 0.8)])
GUIDE = render_song(SPEC, SR)
BEAT = 60 / SPEC.bpm
VOICE = render_hum(
    [Note(67 if i % 2 else 71, i * BEAT, 0.4) for i in range(int(SPEC.duration_s / BEAT) - 1)], SR
)


def shifted(x: np.ndarray, ms: float) -> np.ndarray:
    k = int(SR * ms / 1000)
    if k >= 0:
        return np.concatenate([np.zeros(k, np.float32), x])[: len(x)]
    return np.concatenate([x[-k:], np.zeros(-k, np.float32)])


@pytest.mark.parametrize("ms", [0, 30, 150, -80, -250, 280])
def test_the_offset_is_found(ms: float) -> None:
    c = check_take(shifted(VOICE, ms), GUIDE, SR)
    assert c.offset_ms is not None and abs(c.offset_ms - ms) <= 10, c.offset_ms
    assert c.confidence >= 0.5


def test_in_time_and_late_are_said_in_words() -> None:
    assert check_take(VOICE, GUIDE, SR).notes[0] == "In time with the guide."
    assert check_take(shifted(VOICE, 150), GUIDE, SR).notes[0] == "Starts 150 ms late."
    assert check_take(shifted(VOICE, -80), GUIDE, SR).notes[0] == "Starts 80 ms early."


def test_no_shared_rhythm_gives_no_number() -> None:
    noise = np.random.default_rng(0).standard_normal(len(GUIDE)).astype(np.float32) * 0.1
    c = check_take(noise, GUIDE, SR)
    assert c.offset_ms is None and c.confidence < 0.3
    assert c.notes[0].startswith("Couldn't line the take up")


def test_clipping_quiet_and_length_are_flagged() -> None:
    loud = check_take(np.clip(VOICE * 8, -1, 1), GUIDE, SR)
    assert loud.clipped_percent > 1 and any("Clipping" in n for n in loud.notes)
    quiet = check_take(VOICE * 0.005, GUIDE, SR)
    assert quiet.level_dbfs < -35 and any("Very quiet" in n for n in quiet.notes)
    short = check_take(VOICE[: SR * 5], GUIDE, SR)
    assert any("long; the song is" in n for n in short.notes)


def test_a_clean_take_has_no_warnings() -> None:
    c = check_take(VOICE, GUIDE, SR)
    assert c.notes == ["In time with the guide."] and c.clipped_percent == 0
