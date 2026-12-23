"""Own voice, step 7a (OMU_CHANGES §7a): check a vocal recorded over a guide (D-094).

The guide is the version's master until stems exist. The check answers what a singer needs to
know before using a take: is it in time with the guide (the offset that lines it up), is it loud
enough, does it clip, and how long is it compared with the song. Timing comes from
cross-correlating onset envelopes (where sounds start), so it works when the take follows the
guide's rhythm; when the two share no rhythm, the confidence is low and the check says so
rather than reporting a number it can't stand behind. Plain numpy: no model, no GPU.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

FRAME_S = 0.01  # 10 ms envelope frames
MAX_SHIFT_S = 2.0
MIN_CONFIDENCE = 0.3
QUIET_DBFS = -35.0
CLIP_LEVEL = 0.999


@dataclass(frozen=True)
class AlignmentCheck:
    offset_ms: float | None  # positive: the take starts late; shift it earlier by this much
    confidence: float  # 0..1, peak of the normalised cross-correlation
    level_dbfs: float  # RMS of the take's loud parts
    peak_dbfs: float
    clipped_percent: float
    duration_s: float
    guide_duration_s: float
    notes: list[str]

    def to_json(self) -> dict[str, object]:
        return asdict(self)


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1) if x.ndim > 1 else x


def _onset_envelope(x: np.ndarray, sr: int) -> np.ndarray:
    hop = max(1, int(FRAME_S * sr))
    n = len(x) // hop
    if n < 2:
        return np.zeros(1)
    frames = x[: n * hop].reshape(n, hop)
    rms = np.sqrt(np.mean(frames**2, axis=1) + 1e-12)
    rise = np.maximum(np.diff(np.log(rms)), 0)  # where the sound gets louder
    rise -= rise.mean()
    std = rise.std()
    return rise / std if std > 0 else rise


def _db(v: float) -> float:
    return round(float(20 * np.log10(max(v, 1e-9))), 1)


def check_take(take: np.ndarray, guide: np.ndarray, sr: int) -> AlignmentCheck:
    take, guide = _mono(take).astype(np.float64), _mono(guide).astype(np.float64)
    env_t, env_g = _onset_envelope(take, sr), _onset_envelope(guide, sr)
    max_lag = int(MAX_SHIFT_S / FRAME_S)
    n = min(len(env_t), len(env_g))
    best_lag, best = 0, 0.0
    if n > 2 * max_lag:
        scores = {}
        for lag in range(-max_lag, max_lag + 1):
            a = env_t[max(0, lag) : n + min(0, lag)]
            b = env_g[max(0, -lag) : n - max(0, lag)]
            m = min(len(a), len(b))
            scores[lag] = float(np.dot(a[:m], b[:m]) / m) if m else 0.0
        best = max(scores.values())
        # A take on the beat lines up almost as well one beat off as on time. Assume the singer
        # is less than half a beat out: of the lags within 10 % of the best, take the smallest.
        best_lag = min((lag for lag, r in scores.items() if r >= 0.9 * best), key=abs)
    confidence = round(min(1.0, max(0.0, best)), 2)
    offset = round(best_lag * FRAME_S * 1000, 0) if confidence >= MIN_CONFIDENCE else None

    frame = max(1, int(0.05 * sr))
    k = len(take) // frame
    loud = np.sqrt(np.mean(take[: k * frame].reshape(k, frame) ** 2, axis=1)) if k else np.zeros(1)
    active = loud[loud > loud.max() * 0.1] if loud.max() > 0 else loud
    level = _db(float(np.sqrt(np.mean(active**2))))
    peak = _db(float(np.max(np.abs(take)))) if take.size else -180.0
    clipped = round(100 * float(np.mean(np.abs(take) >= CLIP_LEVEL)), 2) if take.size else 0.0
    duration, guide_duration = round(len(take) / sr, 2), round(len(guide) / sr, 2)

    notes: list[str] = []
    if offset is None:
        notes.append(
            "Couldn't line the take up with the guide (no shared rhythm found); check it by ear."
        )
    elif abs(offset) >= 20:
        notes.append(f"Starts {abs(offset):.0f} ms {'late' if offset > 0 else 'early'}.")
    else:
        notes.append("In time with the guide.")
    if clipped > 0.01:
        notes.append(f"Clipping in {clipped:g} % of the samples: record a little quieter.")
    if level < QUIET_DBFS:
        notes.append(f"Very quiet ({level:g} dBFS): record closer or turn the input up.")
    if guide_duration and abs(duration - guide_duration) > max(2.0, 0.1 * guide_duration):
        notes.append(f"{duration:g} s long; the song is {guide_duration:g} s.")
    return AlignmentCheck(offset, confidence, level, peak, clipped, duration, guide_duration, notes)
