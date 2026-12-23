"""The native DSP (D-055) on synthetic signals with known answers."""

from __future__ import annotations

import io

import numpy as np
import pytest
import soundfile as sf

from omu.providers.audio import BusSettings, EqBand
from omu.providers.dsp import (
    Audio,
    analyze_sync,
    decode,
    estimate_key,
    estimate_tempo,
    integrated_lufs,
    master_sync,
    mix_bus_sync,
    true_peak_db,
)

SR = 22_050
RNG = np.random.default_rng(7)


def wav(samples: np.ndarray, rate: int = 44_100) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, samples.astype(np.float32), rate, format="WAV", subtype="FLOAT")
    return buf.getvalue()


def beats(bpm: float, seconds: float = 30.0, sr: int = SR) -> np.ndarray:
    """Kick on every beat (accented on 1 and 3), a quiet hat on the off-beats, light noise."""
    y = 0.02 * RNG.standard_normal(int(sr * seconds)).astype(np.float32)
    period = 60 / bpm
    for k, t in enumerate(np.arange(0, seconds, period)):
        i = int(t * sr)
        if i + 300 < len(y):
            y[i : i + 300] += np.hanning(300) * (0.9 if k % 2 == 0 else 0.7)
        j = int((t + period / 2) * sr)
        if j + 120 < len(y):
            y[j : j + 120] += np.hanning(120) * 0.15
    return y


def chords(
    roots_and_thirds: list[tuple[float, float, float]], seconds_each: float = 3.0
) -> np.ndarray:
    """Triads of harmonic tones (three partials each), one after another."""
    t = np.arange(int(SR * seconds_each)) / SR
    out = []
    for freqs in roots_and_thirds:
        tone = sum((0.5**h) * np.sin(2 * np.pi * f * (h + 1) * t) for f in freqs for h in range(3))
        out.append(0.2 * tone * np.hanning(len(t)) ** 0.2)
    return np.concatenate(out).astype(np.float32)


def hz(note: int) -> float:
    """MIDI note number -> Hz."""
    return 440.0 * 2 ** ((note - 69) / 12)


def triad(root: int, minor: bool) -> tuple[float, float, float]:
    return hz(root), hz(root + (3 if minor else 4)), hz(root + 7)


@pytest.mark.parametrize("bpm", [92, 120, 128, 148])
def test_known_tempo_within_one_bpm(bpm: int) -> None:
    measured = estimate_tempo(beats(bpm))
    assert measured is not None and abs(measured - bpm) <= 1.0


def test_tempo_needs_a_few_seconds() -> None:
    assert estimate_tempo(beats(120, seconds=2)) is None


def test_known_keys() -> None:
    # A minor: Am Dm E Am (harmonic minor dominant), with the tonic chord weighted.
    a_minor = chords(
        [triad(57, True), triad(62, True), triad(64, False), triad(57, True), triad(57, True)]
    )
    assert estimate_key(a_minor) == "A minor"
    # C major: C F G C.
    c_major = chords(
        [triad(60, False), triad(65, False), triad(67, False), triad(60, False), triad(60, False)]
    )
    assert estimate_key(c_major) == "C major"


def music_like(seconds: float = 12.0, rate: int = 44_100, level: float = 0.1) -> np.ndarray:
    """Stereo noise shaped like a mix (more lows), with transients, at a modest level."""
    n = int(seconds * rate)
    noise = RNG.standard_normal((n, 2))
    spectrum = np.fft.rfft(noise, axis=0)
    freqs = np.fft.rfftfreq(n, 1 / rate)[:, None]
    shaped = np.fft.irfft(spectrum / np.sqrt(1 + freqs / 200), n, axis=0)
    shaped /= np.max(np.abs(shaped))
    hits = np.zeros(n)
    hits[:: rate // 2] = 1.0
    env = np.convolve(hits, np.exp(-np.arange(4000) / 600), mode="same")
    return (level * shaped * (0.5 + env[:, None])).astype(np.float32)


@pytest.mark.parametrize(("target", "ceiling"), [(-14.0, -1.0), (-9.0, -1.0), (-16.0, -2.0)])
def test_master_hits_the_loudness_target_under_the_true_peak_ceiling(
    target: float, ceiling: float
) -> None:
    result = master_sync(wav(music_like()), target, ceiling)
    mastered = decode(result.data)
    assert result.loudness_lufs is not None
    assert abs(result.loudness_lufs - target) <= 0.5
    assert abs(integrated_lufs(mastered) - target) <= 0.5  # type: ignore[operator]
    assert true_peak_db(mastered) <= ceiling + 0.05  # 24-bit rounding


def test_true_peak_sees_intersample_peaks() -> None:
    # A sine at a quarter of the sample rate, sampled 45 degrees off its peaks: every sample
    # reads 0.707 of the real peak (-3 dB), which only oversampling recovers.
    rate = 48_000
    t = np.arange(rate) / rate
    x = np.sin(2 * np.pi * (rate / 4) * t + np.pi / 4).astype(np.float32)
    audio = Audio(np.stack([x, x], 1), rate)
    sample_peak_db = 20 * np.log10(np.max(np.abs(x)))
    assert sample_peak_db == pytest.approx(-3.01, abs=0.05)
    assert true_peak_db(audio) == pytest.approx(0.0, abs=0.3)


def test_neutral_bus_settings_leave_the_mix_unchanged() -> None:
    src = music_like(seconds=6)
    out = decode(mix_bus_sync(wav(src), BusSettings()))
    assert np.allclose(out.samples, src, atol=1e-5)


def test_bus_eq_width_and_safety() -> None:
    src = music_like(seconds=6)
    data = wav(src)
    before = analyze_sync(data)
    boosted = analyze_sync(
        mix_bus_sync(data, BusSettings(eq=(EqBand("low_shelf", 150, 6.0),), stereo_width=1.3))
    )
    assert boosted.band_db["low"] > before.band_db["low"] + 1.0
    assert (boosted.stereo_width or 0) > (before.stereo_width or 0)
    loud = decode(mix_bus_sync(data, BusSettings(output_gain_db=30)))
    assert float(np.max(np.abs(loud.samples))) <= 0.981  # the bus never clips


def test_analyzer_reports_every_measurement() -> None:
    mono = beats(120, seconds=24, sr=44_100)
    f = analyze_sync(wav(np.stack([mono, mono * 0.9], 1)))
    assert f.duration_s == pytest.approx(24, abs=0.01)
    assert f.bpm is not None and abs(f.bpm - 120) <= 1
    assert f.loudness_lufs is not None and f.true_peak_db is not None and f.crest_db is not None
    assert set(f.band_db) == {"low", "mid", "high"}
    assert f.stereo_width is not None and f.stereo_width < 0.01  # nearly mono
    assert f.sections and f.sections[0].startswith("part 1 (0:00-")


def test_mix_plans_stored_before_bus_mixing_still_load() -> None:
    from omu.pipeline.nodes.mixing import bus_settings
    from omu.pipeline.schemas import MixPlan

    old = MixPlan.model_validate(
        {"stems": [{"stem": "vocals", "gain_db": 0.0}], "bus_notes": "gentle glue"}
    )
    assert old.bus_notes == "gentle glue" and old.stems[0].stem == "vocals"
    assert bus_settings(old) == BusSettings()  # a legacy plan means no bus processing
