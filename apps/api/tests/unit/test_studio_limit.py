"""The loudness lift is held back where it would drive the limiter hard (owner, 2026-12-17, D-175):
on the active AI Mix of take 3 the lift put the peaks at +7.8 dBFS and the -1 dBFS limiter cut up
to 8.8 dB. The limiter now works at most LIMIT_MAX_DB on what the clip plays."""

from __future__ import annotations

import numpy as np
import pytest

from omu.studio import process as P
from omu.studio import render
from tests.unit.test_studio_noise import RATE, instrumental, take


def peaky() -> np.ndarray:
    """A quiet take with sharp peaks (a high crest), as a close consonant or a loud word gives."""
    x = take(-25.0, noise_db=-75.0)
    for t in (3.0, 3.6, 7.4, 8.1):
        i = int(t * RATE)
        x[i : i + 200] += 0.2 * np.hanning(200)[:, None].astype(np.float32)  # about -14 dBFS
    return x


def pre_limiter_peaks(monkeypatch: pytest.MonkeyPatch, op: str, x: np.ndarray) -> list[float]:
    seen: list[float] = []
    real = render.peak_limit

    def spy(y: np.ndarray, rate: int, ceiling_db: float, release_ms: float = 60.0) -> np.ndarray:
        seen.append(20 * float(np.log10(np.max(np.abs(y)) + 1e-12)))
        return real(y, rate, ceiling_db, release_ms)

    monkeypatch.setattr(render, "peak_limit", spy)
    inst = P.measure(instrumental() * 2.5, RATE)  # a loud song: about -6 LUFS
    v = P.measure(x, RATE)
    part = (0.0, 12.0)
    if op == "ai_mix":
        P.apply_mix(x, RATE, P.rule_mix(v, inst, 100.0), inst.lufs, part)
    elif op == "ai_master":
        P.master_take(x, RATE, v, inst, part)
    else:
        P.enhance(x, RATE, v, part)
    return seen


# Enhance aims at -16 LUFS: even this take stays under the cap there (the cap is in `to_lufs`).
@pytest.mark.parametrize("op", ["ai_mix", "ai_master"])
def test_the_limiter_works_at_most_about_3_db(op: str, monkeypatch: pytest.MonkeyPatch) -> None:
    peaks = pre_limiter_peaks(monkeypatch, op, peaky())
    assert peaks, "the limiter wasn't reached"
    assert max(peaks) <= -1.0 + P.LIMIT_MAX_DB + 0.1, (
        f"{op}: {max(peaks):+.1f} dBFS into the limiter"
    )


def test_a_lift_that_fits_is_unchanged() -> None:
    x = take(-25.0, noise_db=-75.0)
    _, gain = P.to_lufs(x, RATE, -30.0)
    plain = P.integrated_lufs(P.Audio(x, RATE))
    assert plain is not None
    assert gain == pytest.approx(-30.0 - plain, abs=0.01)


def test_the_cap_is_measured_on_what_the_clip_plays() -> None:
    """A peak outside the clip's part isn't heard: it doesn't hold the lift back."""
    x = take(-25.0, noise_db=-75.0)
    x[int(11.5 * RATE) : int(11.5 * RATE) + 200] += 0.3  # a bump after the clip ends
    _, gain = P.to_lufs(x, RATE, -10.0, (0.0, 11.0))
    _, free = P.to_lufs(x[: int(11 * RATE)], RATE, -10.0, (0.0, 11.0))
    assert gain == pytest.approx(free, abs=0.01)
