"""The converted vocal's clean-up and remix (D-160), on the server's CPU.

After a voice converter has sung the AI vocal in the owner's voice, this puts it back in the song:

1. **align** it with the original AI vocal (converters can add a few milliseconds of delay);
2. **EQ match**: move its long-term tone toward the original's, by at most 6 dB per band, so it
   sits where the arrangement left room for a vocal;
3. **de-ess**: the Studio's split-band de-esser (converters often sharpen s and sh);
4. **soften breaths**: quiet, noisy, unpitched moments are turned down (converters make breaths
   buzzy);
5. **level match** to the original vocal's sung parts;
6. **space**: if the original had more reverb tail than the converted vocal, a matching
   synthetic tail is added (decaying noise; the decay is estimated from the original);
7. **remix** with the instrumental under a peak ceiling. The bus mix and mastering follow as usual;
8. **check** the result against the take it replaces (`problems`): a conversion that is silent,
   has broken samples, is longer or shorter than the original vocal, doesn't follow its timing,
   needed a huge level change, or makes a remix much quieter or louder than the take is refused,
   and stage 8 keeps the original take instead (D-172).

numpy and scipy only (no pedalboard, whose GPL licence is an open owner decision, D-055).

**What this cannot do:** repair a bad conversion, remove separator leftovers (other instruments,
backing vocals) or make the voice more like the owner's. The checks are measurements of timing and
level: they catch a broken result, not one that merely sounds worse. Every number here is a
measurement on the audio; whether the result sounds right needs ears. Unverified on real
converted vocals.
"""

from __future__ import annotations

import io
from math import gcd
from typing import Any

import numpy as np
import soundfile as sf
from scipy.signal import fftconvolve, firwin2, resample_poly, welch

from omu.studio.render import _deess, peak_limit

FRAME_S = 0.02
BANDS_HZ = [63, 125, 250, 500, 1000, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000]
EQ_MAX_DB = 6.0
DEESS_HZ, DEESS_DB = 6000.0, 4.0
BREATH_DB = 6.0
# The checks (8): beyond any of these the take is kept.
SILENT_DB = -60.0  # the converted vocal's sung level, dBFS
MAX_LENGTH_DIFF = 0.02  # 2% of the original vocal's length (a 3-minute song: 3.6 s)
MIN_FOLLOW = 0.5  # envelope correlation with the original vocal after alignment
MAX_GAIN_DB = 24.0
MAX_LOUDNESS_DIFF_DB = 3.0  # remix against the take, RMS over the whole song


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1).astype(np.float32) if x.ndim > 1 else x.astype(np.float32)


def _db(v: float) -> float:
    return float(20 * np.log10(max(v, 1e-12)))


def _frames(x: np.ndarray, sr: int) -> tuple[np.ndarray, int]:
    n = max(1, int(FRAME_S * sr))
    k = len(x) // n
    return x[: k * n].reshape(k, n), n


def _frame_rms(x: np.ndarray, sr: int) -> np.ndarray:
    f, _ = _frames(x, sr)
    return np.sqrt(np.mean(f**2, axis=1)) if len(f) else np.zeros(0)


# --- 1. alignment -------------------------------------------------------------------------------


def _envelope(x: np.ndarray, sr: int, hop: int) -> np.ndarray:
    a = np.abs(x)
    win = max(1, int(0.005 * sr))
    smooth = np.convolve(a, np.ones(win) / win, mode="same")
    k = len(smooth) // hop
    return smooth[: k * hop].reshape(k, hop).mean(axis=1)


def find_offset(converted: np.ndarray, original: np.ndarray, sr: int, max_s: float = 0.2) -> int:
    """Samples by which `converted` is late against `original` (negative: early). Envelope
    cross-correlation at 1 ms steps: timbre differs after conversion, the rhythm doesn't."""
    hop = max(1, sr // 1000)
    a = _envelope(_mono(converted), sr, hop)
    b = _envelope(_mono(original), sr, hop)
    n = min(len(a), len(b))
    if n == 0:
        return 0
    a, b = a[:n] - a[:n].mean(), b[:n] - b[:n].mean()
    corr = fftconvolve(a, b[::-1], mode="full")
    lags = np.arange(-n + 1, n)
    keep = np.abs(lags) <= int(max_s * 1000)
    best = int(lags[keep][np.argmax(corr[keep])])
    return best * hop


def shift(x: np.ndarray, n: int) -> np.ndarray:
    """Delay by n samples (negative: advance), keeping the length."""
    if n == 0:
        return x
    pad = np.zeros((abs(n), *x.shape[1:]), dtype=x.dtype)
    if n > 0:
        return np.concatenate([pad, x])[: len(x)]
    return np.concatenate([x[-n:], pad])


# --- 2. EQ match --------------------------------------------------------------------------------


def _band_levels(x: np.ndarray, sr: int) -> dict[int, float]:
    f, p = welch(_mono(x), fs=sr, nperseg=4096)
    out = {}
    for c in BANDS_HZ:
        if c >= sr / 2:
            continue
        lo, hi = c / 2 ** (1 / 6), c * 2 ** (1 / 6)
        sel = (f >= lo) & (f < hi)
        out[c] = 10 * float(np.log10(np.mean(p[sel]) + 1e-20)) if sel.any() else -200.0
    return out


def eq_gains(
    x: np.ndarray, ref: np.ndarray, sr: int, max_db: float = EQ_MAX_DB
) -> list[tuple[int, float]]:
    """Per band, the gain that moves x's tone toward ref's (level differences removed: the level
    is matched separately), limited to +-max_db."""
    a, b = _band_levels(x, sr), _band_levels(ref, sr)
    diffs = {c: b[c] - a[c] for c in a if c in b}
    if not diffs:
        return []
    median = float(np.median(list(diffs.values())))
    return [(c, float(np.clip(d - median, -max_db, max_db))) for c, d in sorted(diffs.items())]


def apply_eq(x: np.ndarray, sr: int, gains: list[tuple[int, float]]) -> np.ndarray:
    """A linear-phase FIR through the band gains (no delay: centred)."""
    if not gains or all(abs(g) < 0.05 for _, g in gains):
        return x
    nyq = sr / 2
    freqs = [0.0] + [c / nyq for c, _ in gains] + [1.0]
    amps = (
        [10 ** (gains[0][1] / 20)]
        + [10 ** (g / 20) for _, g in gains]
        + [10 ** (gains[-1][1] / 20)]
    )
    taps = firwin2(2049, freqs, amps)
    if x.ndim == 1:
        mono: np.ndarray = fftconvolve(x, taps, mode="same").astype(np.float32)
        return mono
    return np.stack(
        [fftconvolve(x[:, i], taps, mode="same") for i in range(x.shape[1])], axis=1
    ).astype(np.float32)


# --- 3. de-ess, 4. breaths, 5. level ------------------------------------------------------------


def deess(x: np.ndarray, sr: int, amount_db: float = DEESS_DB) -> np.ndarray:
    return (
        _deess(x[:, None], sr, DEESS_HZ, amount_db)[:, 0]
        if x.ndim == 1
        else _deess(x, sr, DEESS_HZ, amount_db)
    )


def soften_breaths(
    x: np.ndarray, sr: int, amount_db: float = BREATH_DB
) -> tuple[np.ndarray, float]:
    """Turn down quiet, noisy, unpitched frames (breaths, mouth noise) by amount_db. Returns the
    audio and the seconds softened."""
    frames, n = _frames(x, sr)
    if not len(frames):
        return x, 0.0
    rms = np.sqrt(np.mean(frames**2, axis=1))
    loud = float(np.percentile(rms, 90)) or 1e-12
    rel = 20 * np.log10(np.maximum(rms, 1e-12) / loud)
    spec = np.abs(np.fft.rfft(frames * np.hanning(n), axis=1)) + 1e-12
    flatness = np.exp(np.mean(np.log(spec), axis=1)) / np.mean(spec, axis=1)
    breath = (rel > -45) & (rel < -12) & (flatness > 0.3)
    gain_frames = np.where(breath, 10 ** (-amount_db / 20), 1.0)
    gain = np.repeat(gain_frames, n)
    gain = np.concatenate([gain, np.ones(len(x) - len(gain))])
    ramp = max(1, int(0.01 * sr))
    gain = np.convolve(gain, np.ones(ramp) / ramp, mode="same")
    return (x * gain).astype(np.float32), float(breath.sum() * FRAME_S)


def level_gain_db(x: np.ndarray, ref: np.ndarray, sr: int) -> float:
    """The gain that brings x's sung parts to ref's level."""

    def sung(v: np.ndarray) -> float:
        r = _frame_rms(_mono(v), sr)
        if not len(r):
            return 1e-12
        top = float(np.percentile(r, 90))
        keep = r[r > top * 10 ** (-30 / 20)]
        return float(np.sqrt(np.mean(keep**2))) if len(keep) else 1e-12

    return _db(sung(ref)) - _db(sung(x))


# --- 6. space ------------------------------------------------------------------------------------


def _offsets(rms: np.ndarray, loud: float) -> list[int]:
    """Frames where a phrase ends: loud before, then at least 0.3 s clearly below."""
    on = rms > loud * 10 ** (-3 / 20)
    quiet = int(0.3 / FRAME_S)
    out = []
    for i in range(1, len(on) - quiet):
        if on[i - 1] and not on[i] and not on[i : i + quiet].any():
            out.append(i)
    return out


def tail_level_db(x: np.ndarray, sr: int) -> float | None:
    """How loud the tail after phrase ends is, relative to the sung level (dB). None: no tail
    (dry) or no phrase end found."""
    rms = _frame_rms(_mono(x), sr)
    if not len(rms):
        return None
    loud = float(np.percentile(rms, 90)) or 1e-12
    a, b = int(0.06 / FRAME_S), int(0.3 / FRAME_S)
    tails = [float(np.mean(rms[i + a : i + b])) for i in _offsets(rms, loud)]
    tails = [t for t in tails if t > 10 ** (-90 / 20)]
    return _db(float(np.mean(tails))) - _db(loud) if tails else None


def _decay_s(x: np.ndarray, sr: int) -> float:
    """RT60 estimated from the tail's slope after phrase ends; 0.8 s if it can't be read."""
    rms = _frame_rms(_mono(x), sr)
    loud = float(np.percentile(rms, 90)) or 1e-12
    slopes = []
    w = int(0.1 / FRAME_S)
    for i in _offsets(rms, loud):
        e1, e2 = rms[i + 3 : i + 3 + w], rms[i + 3 + w : i + 3 + 2 * w]
        if len(e2) == w and e1.mean() > 0 and e2.mean() > 0:
            slopes.append((_db(float(e1.mean())) - _db(float(e2.mean()))) / 0.1)
    s = float(np.median(slopes)) if slopes else 0.0
    return float(np.clip(60 / s, 0.2, 3.0)) if s > 0 else 0.8


def _reverb(x: np.ndarray, sr: int, rt60: float, seed: int = 0) -> np.ndarray:
    t = np.arange(int(min(rt60 * 1.5, 3.0) * sr)) / sr
    ir = np.random.default_rng(seed).normal(0, 1, len(t)) * np.exp(-6.9 * t / rt60)
    ir /= np.sqrt(np.sum(ir**2))
    out: np.ndarray = fftconvolve(x, ir)[: len(x)].astype(np.float32)
    return out


def match_space(converted: np.ndarray, original: np.ndarray, sr: int) -> tuple[np.ndarray, bool]:
    """Add a reverb tail like the original's when the converted vocal is clearly drier."""
    t_orig = tail_level_db(original, sr)
    if t_orig is None:
        return converted, False
    t_conv = tail_level_db(converted, sr)
    if t_conv is not None and t_conv >= t_orig - 3:
        return converted, False
    wet = _reverb(_mono(converted), sr, _decay_s(original, sr))
    g = 1.0
    for _ in range(2):  # the tail level follows the wet gain closely: two steps settle it
        t_now = tail_level_db(_mono(converted) + g * wet, sr)
        if t_now is None:
            break
        g *= 10 ** ((t_orig - t_now) / 20)
    g = float(np.clip(g, 0.0, 4.0))
    if converted.ndim > 1:
        return (converted + g * wet[:, None]).astype(np.float32), True
    return (converted + g * wet).astype(np.float32), True


# --- 7. remix and the whole chain -----------------------------------------------------------


def _fit(x: np.ndarray, n: int) -> np.ndarray:
    if len(x) >= n:
        return x[:n]
    return np.concatenate([x, np.zeros((n - len(x), *x.shape[1:]), dtype=x.dtype)])


def remix(
    instrumental: np.ndarray, vocal: np.ndarray, sr: int, ceiling_db: float = -1.0
) -> np.ndarray:
    """The instrumental plus the vocal, the instrumental's length, never above the ceiling."""
    inst = instrumental if instrumental.ndim > 1 else instrumental[:, None]
    voc = vocal if vocal.ndim > 1 else vocal[:, None]
    if voc.shape[1] != inst.shape[1]:
        voc = np.repeat(voc[:, :1], inst.shape[1], axis=1)
    mixed = (inst + _fit(voc, len(inst))).astype(np.float32)
    out = peak_limit(mixed, sr, ceiling_db)
    return out if instrumental.ndim > 1 else out[:, 0]


def _follow(converted: np.ndarray, original: np.ndarray, sr: int) -> float:
    """How well the converted vocal's loudness follows the original's over time (0 to 1): the
    words and phrases land at the same moments. 10 ms envelopes, Pearson correlation."""
    hop = max(1, sr // 100)
    a, b = _envelope(_mono(converted), sr, hop), _envelope(_mono(original), sr, hop)
    n = min(len(a), len(b))
    if n < 2 or float(np.std(a[:n])) == 0 or float(np.std(b[:n])) == 0:
        return 0.0
    return float(np.corrcoef(a[:n], b[:n])[0, 1])


def _rms_db(x: np.ndarray) -> float:
    return _db(float(np.sqrt(np.mean(np.square(_mono(x)))))) if len(x) else -240.0


def finish(
    converted: np.ndarray,
    original: np.ndarray,
    instrumental: np.ndarray,
    sr: int,
    take: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """The converted vocal cleaned up and remixed. Returns the remix and what was done, with
    `problems`: empty when the remix may replace the take (`take`: the song as generated)."""
    problems: list[str] = []
    if not np.isfinite(converted).all():
        problems.append("the converted vocal has invalid samples (NaN or infinite)")
        converted = np.nan_to_num(converted, nan=0.0, posinf=0.0, neginf=0.0)
    o = _mono(original)
    raw = _mono(converted)
    if len(o) and abs(len(raw) - len(o)) > MAX_LENGTH_DIFF * len(o):
        diff = 100 * (len(raw) - len(o)) / len(o)
        problems.append(
            f"the converted vocal is {abs(diff):.1f}% {'longer' if diff > 0 else 'shorter'} "
            "than the original (the words would drift off the beat)"
        )
    c = _fit(raw, len(o))
    sung_db = _rms_db(c[np.abs(c) > 0]) if np.any(c) else -240.0
    silent = sung_db < SILENT_DB
    if silent:
        problems.append("the converted vocal is silent")
    offset = find_offset(c, o, sr)
    c = shift(c, -offset)
    follow = _follow(c, o, sr)
    if not silent and follow < MIN_FOLLOW:
        problems.append(
            f"the converted vocal doesn't follow the original's timing (match {follow:.2f}, "
            f"needs {MIN_FOLLOW})"
        )
    gains = eq_gains(c, o, sr)
    c = apply_eq(c, sr, gains)
    c = deess(c, sr)
    c, breaths = soften_breaths(c, sr)
    gain = level_gain_db(c, o, sr)
    if not silent and abs(gain) > MAX_GAIN_DB:
        problems.append(f"the converted vocal needed {gain:+.0f} dB to match the original")
    c = (c * 10 ** (float(np.clip(gain, -MAX_GAIN_DB, MAX_GAIN_DB)) / 20)).astype(np.float32)
    c, added = match_space(c, o, sr)
    out = remix(instrumental, c, sr)
    loudness_diff = None
    if take is not None:
        loudness_diff = _rms_db(out) - _rms_db(take)
        if abs(loudness_diff) > MAX_LOUDNESS_DIFF_DB:
            problems.append(
                f"the remix is {abs(loudness_diff):.1f} dB "
                f"{'louder' if loudness_diff > 0 else 'quieter'} than the original take"
            )
    report = {
        "offset_ms": round(offset * 1000 / sr, 1),
        "eq": [[f, round(g, 1)] for f, g in gains],
        "deess_db": DEESS_DB,
        "breaths_softened_s": round(breaths, 2),
        "gain_db": round(gain, 1),
        "space_added": added,
        "follow": round(follow, 2),
        "loudness_vs_take_db": None if loudness_diff is None else round(loudness_diff, 1),
        "problems": problems,
    }
    return out, report


def _read(data: bytes, rate: int | None = None) -> tuple[np.ndarray, int]:
    x, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    if rate and sr != rate:
        g = gcd(rate, sr)
        x = resample_poly(x, rate // g, sr // g, axis=0).astype(np.float32)
        sr = rate
    return x, sr


def finish_wav(
    converted: bytes, original: bytes, instrumental: bytes, take: bytes | None = None
) -> tuple[bytes, dict[str, Any]]:
    """finish() on audio files, resampled to the instrumental's rate. Returns a 24-bit WAV."""
    inst, sr = _read(instrumental)
    orig, _ = _read(original, sr)
    conv, _ = _read(converted, sr)
    whole = _read(take, sr)[0] if take is not None else None
    out, report = finish(conv, orig, inst, sr, take=whole)
    buf = io.BytesIO()
    sf.write(buf, out, sr, format="WAV", subtype="PCM_24")
    return buf.getvalue(), report


def tag_wav(data: bytes, comment: str) -> bytes:
    """The same WAV with `comment` in its INFO chunk (ICMT), so the disclosure travels with a
    downloaded file. The samples and their format are unchanged."""
    with sf.SoundFile(io.BytesIO(data)) as f:
        x, sr, subtype = f.read(dtype="float64", always_2d=True), f.samplerate, f.subtype
    buf = io.BytesIO()
    with sf.SoundFile(buf, "w", sr, x.shape[1], format="WAV", subtype=subtype) as out:
        out.comment = comment
        out.write(x)
    return buf.getvalue()
