"""The native analyzer on locally generated songs whose tempo, key and structure are known
(D-086). The errors are measured, and the assertions say what the analyzer actually achieves,
not what we'd like: tempo is tight, key is right except one relative-minor confusion, and
structure is coarse (one boundary found, within about 4 s of a true one)."""

from __future__ import annotations

import pytest

from omu.providers.dsp import analyze_sync
from omu.testaudio import (
    MAJOR_STEPS,
    NOTE_NAMES,
    REFERENCE_SET,
    Note,
    Section,
    SongSpec,
    render_hum,
    render_song,
    wav_bytes,
)

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")

RESULTS = {spec.bpm: analyze_sync(wav_bytes(render_song(spec))) for spec in REFERENCE_SET}


def _relative(key: str) -> str:
    """The relative major/minor: same notes, different centre (A minor <-> C major)."""
    tonic, mode = key.split()
    i = NOTE_NAMES.index(tonic)
    return (
        f"{NOTE_NAMES[(i + 3) % 12]} major"
        if mode == "minor"
        else f"{NOTE_NAMES[(i - 3) % 12]} minor"
    )


def _boundary_seconds(part: str) -> float:
    start = part.split("(")[1].split("-")[0]
    m, s = start.split(":")
    return int(m) * 60 + int(s)


@pytest.mark.parametrize("spec", REFERENCE_SET, ids=[f"{s.bpm:g}-{s.key}" for s in REFERENCE_SET])
def test_tempo_is_within_a_bpm_of_the_truth(spec: SongSpec) -> None:
    measured = RESULTS[spec.bpm].bpm
    assert measured is not None and abs(measured - spec.bpm) <= 1.0, measured


def test_key_is_right_on_five_of_six_and_the_miss_is_the_relative_key() -> None:
    wrong = {s.key: RESULTS[s.bpm].key for s in REFERENCE_SET if RESULTS[s.bpm].key != s.key}
    # Measured 2026-10-21: only G major came back as E minor, its relative minor (same notes).
    assert len(wrong) <= 1, wrong
    for truth, got in wrong.items():
        assert got == _relative(truth), (truth, got)


@pytest.mark.parametrize("spec", REFERENCE_SET, ids=[f"{s.bpm:g}-{s.key}" for s in REFERENCE_SET])
def test_each_found_boundary_is_near_a_true_one(spec: SongSpec) -> None:
    parts = RESULTS[spec.bpm].sections
    assert parts, "no structure found"
    truth = spec.boundaries()[1:]
    for part in parts[1:]:
        found = _boundary_seconds(part)
        error = min(abs(found - t) for t in truth)
        assert error <= 4.5, (found, truth)  # measured worst case: 4.0 s


def test_generated_audio_is_what_it_says() -> None:
    spec = SongSpec(120, "C", "major", [Section("a", 2, [1])])
    samples = render_song(spec)
    assert len(samples) == pytest.approx(spec.duration_s * 22050, abs=1)
    assert spec.boundaries() == [0.0] and spec.duration_s == pytest.approx(4.0)
    assert float(abs(samples).max()) == pytest.approx(0.8, abs=1e-3)
    hum = render_hum([Note(60 + MAJOR_STEPS[2], 0.0, 0.5)])
    assert len(hum) == pytest.approx((0.5 + 0.3) * 22050, abs=1)


@pytest.mark.xfail(
    strict=True, reason="known limit (D-086): structure on a 32 s song is off by 12 s"
)
def test_a_short_two_section_song_gets_its_boundary() -> None:
    spec = SongSpec(
        120,
        "C",
        "major",
        [Section("verse", 8, [1, 4, 5, 1], 0.7), Section("chorus", 8, [4, 5, 6, 4], 1.0)],
    )
    parts = analyze_sync(wav_bytes(render_song(spec))).sections
    assert len(parts) >= 2 and abs(_boundary_seconds(parts[1]) - 16.0) <= 4.5
