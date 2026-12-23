"""Studio vocal processing (D-118): real DSP that changes the sound in the measured direction,
keeps the timing, and builds a different chain for a different song."""

from __future__ import annotations

import numpy as np
import pytest

from omu.studio.process import (
    apply_mix,
    clean,
    denoise,
    enhance,
    measure,
    rule_mix,
    saturate,
)

SR = 44_100


def voice(seconds: float = 4.0, noise: float = 0.01, seed: int = 0) -> np.ndarray:
    """A sung-like tone with harmonics and syllables, over steady background noise."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    syll = (np.sin(2 * np.pi * 2.5 * t) > 0).astype(np.float32) * 0.9 + 0.1
    tone = sum(np.sin(2 * np.pi * 220 * k * t) / k for k in range(1, 8)) * 0.15
    x = tone * syll + rng.standard_normal(len(t)) * noise
    return np.stack([x, x], axis=1).astype(np.float32)


def bed(seconds: float, *, bass: float, bright: float, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    x = bass * np.sin(2 * np.pi * 55 * t) + bright * rng.standard_normal(len(t))
    return np.stack([x, x * 0.9], axis=1).astype(np.float32)


def test_measurements_see_noise_clipping_and_bands() -> None:
    quiet = measure(voice(noise=0.001), SR)
    noisy = measure(voice(noise=0.05), SR)
    assert noisy.noise_floor_db > quiet.noise_floor_db + 10
    clipped = measure(np.clip(voice() * 20, -1, 1), SR)
    assert clipped.clipped_pct > 1 and quiet.clipped_pct == 0
    assert set(quiet.band_db) == {"low", "low_mid", "mid", "presence", "sibilance", "air"}


def test_denoise_lowers_the_noise_between_syllables_and_keeps_the_length() -> None:
    x = voice(noise=0.03)
    y = denoise(x, SR, 1.0)
    assert y.shape == x.shape
    gaps = (np.sin(2 * np.pi * 2.5 * (np.arange(len(x)) / SR)) <= 0)[: len(x)]
    assert float(np.std(y[gaps, 0])) < float(np.std(x[gaps, 0])) * 0.7


def test_clean_and_enhance_change_the_sound_and_keep_the_timing() -> None:
    x = voice(noise=0.02)
    m = measure(x, SR)
    for fn in (clean, enhance):
        y, steps = fn(x, SR, m)
        assert y.shape == x.shape and steps
        assert not np.allclose(y, x)
        assert float(np.max(np.abs(y))) <= 1.0
    y, _ = enhance(x, SR, m)
    after = measure(y, SR)
    assert after.lufs is not None and abs(after.lufs - (-16.0)) < 1.5  # a steady loudness
    assert after.peak_db <= -0.5  # the limiter's ceiling


def test_different_songs_get_different_chains() -> None:
    v = measure(voice(), SR)
    heavy_slow = rule_mix(v, measure(bed(4, bass=0.6, bright=0.2), SR), 72)
    light_fast = rule_mix(v, measure(bed(4, bass=0.0, bright=0.01), SR), 140)  # no bass at all
    assert heavy_slow != light_fast
    assert heavy_slow.high_pass_hz > light_fast.high_pass_hz  # a bass-heavy bed: cut more lows
    assert heavy_slow.reverb_wet > light_fast.reverb_wet  # a slow song: more space
    assert heavy_slow.delay_ms == pytest.approx(60_000 / 72 / 2, abs=0.1)  # an eighth note
    assert light_fast.delay_ms == pytest.approx(60_000 / 140 / 2, abs=0.1)
    assert rule_mix(v, None, None).delay_ms == 0  # no tempo, no synced delay


def test_the_mix_sits_the_vocal_at_a_level_relative_to_the_instrumental() -> None:
    x = voice()
    inst = measure(bed(4, bass=0.3, bright=0.1), SR)
    params = rule_mix(measure(x, SR), inst, 100)
    y = apply_mix(x, SR, params, inst.lufs)
    out = measure(y, SR)
    assert inst.lufs is not None and out.lufs is not None
    assert abs(out.lufs - (inst.lufs + params.level_vs_instrumental_db)) < 1.5
    assert y.shape == x.shape


def test_saturation_is_gentle() -> None:
    x = voice()
    y = saturate(x, 0.15)
    assert 0.9 < float(np.max(np.abs(y)) / np.max(np.abs(x))) < 1.2


def test_digital_silence_is_not_taken_for_room_noise() -> None:
    x = voice(noise=0.03)
    x[: len(x) // 4] = 0.0  # a muted pre-roll
    y = denoise(x, SR, 1.0)
    gaps = (np.sin(2 * np.pi * 2.5 * (np.arange(len(x)) / SR)) <= 0)[: len(x)]
    gaps[: len(x) // 4] = False
    assert float(np.std(y[gaps, 0])) < float(np.std(x[gaps, 0])) * 0.8


def test_loudness_is_set_on_the_clip_not_the_whole_take() -> None:
    from omu.studio.process import to_lufs

    x = voice(seconds=8)
    x[: 4 * SR] *= 0.1  # a quiet first half; the clip is the loud second half
    y, _ = to_lufs(x, SR, -16.0, (4.0, 4.0))
    seg = measure(y[4 * SR :], SR)
    assert seg.lufs is not None and abs(seg.lufs - (-16.0)) < 1.0


def test_master_is_dsp_and_keeps_the_timing() -> None:
    from omu.studio.process import master_take

    x = voice()
    y, steps = master_take(x, SR, measure(x, SR), None, (0.0, 4.0))
    assert y.shape == x.shape and "-14.0 LUFS" in steps[1]
