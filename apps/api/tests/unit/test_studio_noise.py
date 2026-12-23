"""Noise after the Studio's AI Mix / AI Master (owner, 2026-12-17, D-174): a quiet take raised
to the song's loudness (up to +24 dB) lifted the room's noise in the gaps from about -80 to
-54 dBFS, and AI Mix's reverb rang it out. The gaps must not come back louder than they were."""

from __future__ import annotations

import numpy as np
import pytest
from scipy.signal import butter, sosfilt

from omu.studio import process as P

RATE = 44100
GAPS = [(0.2, 1.8), (5.1, 6.4), (9.6, 11.8)]
PHRASES = [(2.3, 4.7), (6.8, 9.2)]


def take(level_db: float = -35.0, noise_db: float = -80.0, gaps: bool = True) -> np.ndarray:
    rng = np.random.default_rng(1)
    t = np.arange(int(RATE * 12)) / RATE
    v = np.zeros_like(t)
    for a, b in [(2.0, 5.0), (6.5, 9.5)] if gaps else [(0.0, 12.0)]:
        m = (t >= a) & (t < b)
        # 220 Hz with a 5 Hz vibrato of +-2 %: the phase is the integral of the frequency.
        phase = 2 * np.pi * 220 * t[m] - (220 * 0.02 / 5) * np.cos(2 * np.pi * 5 * t[m])
        env = np.hanning(m.sum()) if gaps else np.ones(m.sum())
        v[m] = sum(np.sin(k * phase) / k for k in range(1, 12)) * env
    v *= 10 ** (level_db / 20) / np.max(np.abs(v))
    hiss = rng.standard_normal(len(t))
    fan = sosfilt(butter(2, 300, fs=RATE, output="sos"), rng.standard_normal(len(t)))
    noise = 10 ** (noise_db / 20) * (0.7 * hiss / hiss.std() + 0.7 * fan / fan.std())
    noise += 10 ** ((noise_db - 6) / 20) * np.sin(2 * np.pi * 50 * t)
    x = (v + noise).astype(np.float32)
    return np.stack([x, x], axis=1)


def instrumental() -> np.ndarray:
    y = np.random.default_rng(2).standard_normal(int(RATE * 12)) * 0.1
    return np.stack([y, y], axis=1).astype(np.float32)


def band(x: np.ndarray, lo: float, hi: float) -> float:
    """The noise in the gaps in one band, dB: hum (40-60 Hz), rumble (60-180 Hz), hiss (6-16 kHz).
    The voice (220 Hz and its harmonics up to about 2.6 kHz) and its reverb tail sit elsewhere."""
    from scipy.signal import welch

    seg = np.concatenate([x[int(a * RATE) : int(b * RATE), 0] for a, b in GAPS])
    f, p = welch(seg, RATE, nperseg=8192)
    return float(10 * np.log10(p[(f >= lo) & (f < hi)].sum() * (f[1] - f[0]) + 1e-30))


def level(x: np.ndarray, spans: list[tuple[float, float]]) -> float:
    seg = np.concatenate([x[int(a * RATE) : int(b * RATE), 0] for a, b in spans])
    return float(20 * np.log10(np.sqrt(np.mean(seg**2)) + 1e-12))


def results(x: np.ndarray) -> dict[str, np.ndarray]:
    inst = P.measure(instrumental(), RATE)
    vocal = P.measure(x, RATE)
    part = (0.0, 12.0)
    mix = P.apply_mix(x, RATE, P.rule_mix(vocal, inst, 100.0), inst.lufs, part)
    master, _ = P.master_take(x, RATE, vocal, inst, part)
    enhanced, _ = P.enhance(x, RATE, vocal, part)
    return {"ai_mix": mix, "ai_master": master, "enhance": enhanced}


@pytest.mark.parametrize("op", ["ai_mix", "ai_master", "enhance"])
def test_the_gaps_come_back_no_louder_than_the_raw_take(op: str) -> None:
    x = take()
    y = results(x)[op]
    for name, lo, hi in [("hum", 40, 60), ("rumble", 60, 180), ("hiss", 6000, 16000)]:
        raw, out = band(x, lo, hi), band(y, lo, hi)
        assert out <= raw + 3.0, f"{op}: {name} in the gaps {raw:.1f} -> {out:.1f} dB"
    # ... while the singing is still raised to the song's level
    assert level(y, PHRASES) - level(x, PHRASES) > 12.0


@pytest.mark.parametrize("op", ["ai_mix", "ai_master", "enhance"])
def test_continuous_singing_is_left_alone_by_the_gap_cleanup(op: str) -> None:
    """No gap in the take: nothing to clean, the result is what it was before the fix."""
    x = take(gaps=False)
    before = P.expand_gaps(x, RATE)
    assert np.allclose(before, x)
    y = results(x)[op]
    assert np.isfinite(y).all()


def test_soft_singing_is_kept() -> None:
    """A phrase 20 dB softer than the loud one is singing, not a gap: it isn't turned down."""
    x = take()
    a, b = int(6.5 * RATE), int(9.5 * RATE)
    x[a:b] = (x[a:b] - 0) * 0.1  # the second phrase 20 dB softer (noise included)
    y = P.expand_gaps(x, RATE)
    soft = [(6.8, 9.2)]
    assert abs(level(y, soft) - level(x, soft)) < 1.0


# --- the owner's real takes (measured 2026-12-17): the room noise is only about 25 dB under the
# singing (-55 to -60 dBFS; the phrases peak at -18 to -28), broadband, no hum line. Turning the
# gaps down isn't enough: the same noise is under every phrase and is raised by 20-24 dB with it.
NOISY = {"level_db": -25.0, "noise_db": -60.0}


def band_in(x: np.ndarray, spans: list[tuple[float, float]], lo: float, hi: float) -> float:
    from scipy.signal import welch

    seg = np.concatenate([x[int(a * RATE) : int(b * RATE), 0] for a, b in spans])
    f, p = welch(seg, RATE, nperseg=4096)
    return float(10 * np.log10(p[(f >= lo) & (f < hi)].sum() * (f[1] - f[0]) + 1e-30))


def without_cleanup(monkeypatch: pytest.MonkeyPatch, x: np.ndarray) -> dict[str, np.ndarray]:
    with monkeypatch.context() as m:
        m.setattr(P, "clean_up", lambda y, rate: y, raising=False)
        m.setattr(P, "expand_gaps", lambda y, rate: y)
        return results(x)


@pytest.mark.parametrize("op", ["ai_mix", "ai_master", "enhance"])
def test_the_noise_under_the_singing_is_turned_down_too(
    op: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """During the phrases, the hiss (6-16 kHz, where this voice has nothing) must come out at
    least 6 dB further under the voice (200-2600 Hz) than without the cleanup."""
    x = take(**NOISY)
    before, after = without_cleanup(monkeypatch, x)[op], results(x)[op]

    def hiss_under_voice(y: np.ndarray) -> float:
        return band_in(y, PHRASES, 200, 2600) - band_in(y, PHRASES, 6000, 16000)

    gained = hiss_under_voice(after) - hiss_under_voice(before)
    assert gained >= 6.0, f"{op}: the hiss only {gained:.1f} dB further down under the singing"


@pytest.mark.parametrize("op", ["ai_mix", "ai_master", "enhance"])
def test_the_cleanup_keeps_the_voice(op: str, monkeypatch: pytest.MonkeyPatch) -> None:
    x = take(**NOISY)
    before, after = without_cleanup(monkeypatch, x)[op], results(x)[op]
    change = band_in(after, PHRASES, 200, 2600) - band_in(before, PHRASES, 200, 2600)
    assert abs(change) < 1.0, f"{op}: the voice changed by {change:+.1f} dB"


def test_a_take_without_gaps_is_not_denoised() -> None:
    """Continuous singing: its quietest frames are singing, not the room. Denoising against them
    would eat the voice, so the whole cleanup leaves such a take alone."""
    x = take(gaps=False, **NOISY)
    assert np.allclose(P.clean_up(x, RATE), x)
