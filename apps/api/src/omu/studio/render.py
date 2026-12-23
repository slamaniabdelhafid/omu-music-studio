"""The Studio's offline render (D-118): the project document to audio, the way the browser plays it.

For each audible track: every clip is cut from its source (offset, length), crossfaded with its
active processed version by `intensity`, given its gain and linear fades, and added at its start
(overlaps sum). Then the track's effects run in order, its volume, and its pan with the Web Audio
StereoPannerNode formula. The tracks are summed, the master volume applied, then the master limiter.
This is a real mix of positioned clips, not a concatenation.

Matches the browser preview (apps/web/src/lib/daw/engine.ts) exactly for: clip positions, offsets,
gain, fades, track volume, pan, mute/solo, the crossfade and master volume. Approximate in the
browser (documented in docs/studio/STUDIO-STATUS.md): reverb (pedalboard Freeverb here, a
generated impulse there), the noise gate (none in the preview), the de-esser (a static shelf in
the preview), and both limiters (Web Audio's compressor in the preview).
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping

import numpy as np
import pedalboard as pb
from pedalboard import Pedalboard  # type: ignore[attr-defined]
from scipy.ndimage import minimum_filter1d, uniform_filter1d
from scipy.signal import butter, resample_poly, sosfilt

from omu.providers.dsp import Audio
from omu.studio.model import Clip, Effect, ProjectDoc, Track


def db(x: float) -> float:
    return float(10 ** (x / 20))


def to_rate(audio: Audio, rate: int) -> np.ndarray:
    """Stereo float32 (frames, 2) at `rate`. Mono is duplicated, more channels are folded."""
    x = audio.samples
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    elif x.shape[1] > 2:
        x = np.stack([x[:, 0::2].mean(axis=1), x[:, 1::2].mean(axis=1)], axis=1)
    if audio.rate != rate:
        g = math.gcd(audio.rate, rate)
        x = resample_poly(x, rate // g, audio.rate // g, axis=0)
    return np.ascontiguousarray(x, dtype=np.float32)


def audible(doc: ProjectDoc) -> list[Track]:
    """Mute always silences; when any track is soloed, only soloed tracks play."""
    soloed = any(t.solo for t in doc.tracks)
    return [t for t in doc.tracks if not t.mute and (t.solo or not soloed)]


# Every clip edge ramps over at least this (D-176): a clip with fade 0 that starts or ends
# mid-waveform clicked once a take was raised 20 dB. 5 ms: shorter than any note, long enough that
# the step is gone. The browser preview uses the same (engine.ts DECLICK_S).
DECLICK_S = 0.005


def _fades(n: int, rate: int, fade_in: float, fade_out: float) -> np.ndarray:
    env = np.ones(n, dtype=np.float32)
    edge = min(DECLICK_S, n / rate / 2)
    a = min(round(max(fade_in, edge) * rate), n)
    b = min(round(max(fade_out, edge) * rate), n)
    if a > 0:
        env[:a] *= np.linspace(0.0, 1.0, a, endpoint=False, dtype=np.float32)
    if b > 0:
        env[n - b :] *= np.linspace(1.0, 0.0, b, dtype=np.float32)
    return env


def _segment(source: np.ndarray, start: int, n: int) -> np.ndarray:
    out = np.zeros((n, 2), dtype=np.float32)
    piece = source[start : start + n]
    out[: len(piece)] = piece
    return out


def clip_audio(clip: Clip, sources: Mapping[uuid.UUID, np.ndarray], rate: int) -> np.ndarray:
    n = max(round(clip.duration * rate), 1)
    start = round(clip.offset * rate)
    sig = _segment(sources[clip.asset_id], start, n)
    version = next((v for v in clip.versions if v.id == clip.active_version), None)
    if version is not None and version.asset_id in sources:
        processed = _segment(sources[version.asset_id], start, n)
        sig = sig * (1.0 - clip.intensity) + processed * clip.intensity
    env = _fades(n, rate, clip.fade_in, clip.fade_out) * db(clip.gain_db)
    return sig * env[:, None]


def _deess(x: np.ndarray, rate: int, freq: float, amount_db: float) -> np.ndarray:
    """Split-band de-esser: the band above `freq` is turned down where it is loud (sibilance), by
    up to `amount_db`; the rest passes untouched."""
    if amount_db <= 0 or freq >= rate / 2:
        return x
    sos = butter(4, freq, btype="highpass", fs=rate, output="sos")
    high = sosfilt(sos, x, axis=0).astype(np.float32)
    low = x - high
    level = np.abs(high).mean(axis=1)
    win = max(int(rate * 0.005), 1)
    env = np.convolve(level, np.ones(win) / win, mode="same")
    ref = float(np.percentile(env, 90)) or 1e-9
    over = np.clip(env / ref, 1.0, None)  # >1 where louder than usual: sibilant
    reduction = np.minimum(20 * np.log10(over) * 2, amount_db)
    gain = (10 ** (-reduction / 20)).astype(np.float32)
    out: np.ndarray = (low + high * gain[:, None]).astype(np.float32)
    return out


def peak_limit(x: np.ndarray, rate: int, ceiling_db: float, release_ms: float = 60.0) -> np.ndarray:
    """A clean peak limiter with UNITY gain below the ceiling (as the browser preview's limiter):
    the gain each sample needs, held over +-`release_ms` (a look-ahead and a release in one, so a
    peak is turned down smoothly before and after it, never clipped), then smoothed. pedalboard's
    Limiter adds make-up gain (+3.75 dB as providers/dsp.py uses it), which would make the export
    louder than the playback."""
    if not len(x):
        return x
    ceiling = 10 ** (ceiling_db / 20)
    peak = np.max(np.abs(x), axis=1)
    need = np.minimum(1.0, ceiling / np.maximum(peak, 1e-12))
    if float(need.min()) >= 1.0:
        return x
    r = max(round(rate * release_ms / 1000), 1)
    held = minimum_filter1d(need, size=2 * r + 1, mode="nearest")
    gain = uniform_filter1d(held, size=r, mode="nearest")
    # `held` covers each averaging window, so the average never lets a peak through.
    out: np.ndarray = np.clip(x * gain[:, None], -ceiling, ceiling).astype(np.float32)
    return out


def webaudio_highpass(x: np.ndarray, rate: int, freq: float, q_db: float = 1.0) -> np.ndarray:
    """The browser's BiquadFilterNode "highpass" with its default Q (1, which Web Audio reads in
    dB for this type): the Audio EQ Cookbook (RBJ) formula the spec uses, so the export's low cut
    has the same slope and the same small bump at the cutoff as the preview."""
    if freq <= 0 or freq >= rate / 2:
        return x
    q = 10 ** (q_db / 20)
    w0 = 2 * math.pi * freq / rate
    alpha = math.sin(w0) / (2 * q)
    cos = math.cos(w0)
    b = np.array([(1 + cos) / 2, -(1 + cos), (1 + cos) / 2])
    a = np.array([1 + alpha, -2 * cos, 1 - alpha])
    sos = np.concatenate([b / a[0], a / a[0]])[None, :]
    out: np.ndarray = sosfilt(sos, x, axis=0).astype(np.float32)
    return out


def apply_effect(x: np.ndarray, rate: int, fx: Effect) -> np.ndarray:
    if not fx.enabled or not len(x):
        return x
    p = fx.params
    if fx.type == "deesser":
        return _deess(x, rate, p["frequency_hz"], p["amount_db"])
    if fx.type == "limiter":
        return peak_limit(x, rate, p["ceiling_db"], p["release_ms"])
    chain: list[pb.Plugin] = []
    if fx.type == "eq":
        if p["low_cut_hz"] > 20:
            x = webaudio_highpass(x, rate, p["low_cut_hz"])
        chain += [
            pb.LowShelfFilter(cutoff_frequency_hz=120, gain_db=p["low_gain_db"], q=0.707),
            pb.PeakFilter(cutoff_frequency_hz=p["mid_freq_hz"], gain_db=p["mid_gain_db"], q=1.0),
            pb.HighShelfFilter(cutoff_frequency_hz=8000, gain_db=p["high_gain_db"], q=0.707),
        ]
    elif fx.type == "compressor":
        chain += [
            pb.Compressor(
                threshold_db=p["threshold_db"],
                ratio=max(p["ratio"], 1.0),
                attack_ms=p["attack_ms"],
                release_ms=p["release_ms"],
            ),
            pb.Gain(gain_db=p["makeup_db"]),
        ]
    elif fx.type == "reverb":
        chain.append(
            pb.Reverb(
                room_size=p["room_size"],
                damping=1.0 - p["decay"],
                wet_level=min(1.0, p["dry_wet"] * p["amount"] * 2),
                dry_level=1.0 - p["dry_wet"],
                width=1.0,
            )
        )
    elif fx.type == "delay":
        chain.append(
            pb.Delay(delay_seconds=p["time_ms"] / 1000, feedback=p["feedback"], mix=p["dry_wet"])
        )
    elif fx.type == "chorus":
        chain.append(
            pb.Chorus(rate_hz=p["rate_hz"], depth=p["depth"], centre_delay_ms=7.0, mix=p["dry_wet"])
        )
    elif fx.type == "gate":
        chain.append(pb.NoiseGate(threshold_db=p["threshold_db"], release_ms=p["release_ms"]))
    if not chain:
        return x
    out: np.ndarray = Pedalboard(chain)(x.T.astype(np.float32), rate).T
    return out.astype(np.float32)


def pan_stereo(x: np.ndarray, pan: float) -> np.ndarray:
    """Web Audio's StereoPannerNode for stereo input (the spec's formula), so export pans as the
    browser does: unity at the centre; a side keeps its channel and takes in the other."""
    if abs(pan) < 1e-6:
        return x
    xpan = pan + 1 if pan <= 0 else pan
    gl, gr = math.cos(xpan * math.pi / 2), math.sin(xpan * math.pi / 2)
    left, right = x[:, 0], x[:, 1]
    if pan <= 0:
        out = np.stack([left + right * gl, right * gr], axis=1)
    else:
        out = np.stack([left * gl, right + left * gr], axis=1)
    return out.astype(np.float32)


def render_track(
    track: Track, sources: Mapping[uuid.UUID, np.ndarray], rate: int, frames: int
) -> np.ndarray:
    """One track: clips placed, then effects, volume and pan (no master)."""
    out = np.zeros((frames, 2), dtype=np.float32)
    for clip in track.clips:
        sig = clip_audio(clip, sources, rate)
        at = round(clip.start * rate)
        if at >= frames:
            continue
        end = min(at + len(sig), frames)
        out[at:end] += sig[: end - at]
    for fx in track.effects:
        out = apply_effect(out, rate, fx)[:frames]
    out *= db(track.volume_db)
    return pan_stereo(out, track.pan)


TAIL_S = 4.0  # room for reverb and delay to ring out after the last clip


def _has_tail(doc: ProjectDoc) -> bool:
    return any(
        fx.enabled and fx.type in ("reverb", "delay") for t in audible(doc) for fx in t.effects
    )


def frames_for(doc: ProjectDoc) -> int:
    """The render's length: the end of the last clip, plus a tail when an audible track has a
    reverb or delay (the browser lets them ring; trailing silence is trimmed afterwards)."""
    tail = TAIL_S if _has_tail(doc) else 0.0
    return max(math.ceil((doc.end_s() + tail) * doc.sample_rate), 1)


def trim_tail(x: np.ndarray, doc: ProjectDoc, floor_db: float = -90.0) -> np.ndarray:
    """Cut the silence after the tail, never before the last clip's end."""
    end = math.ceil(doc.end_s() * doc.sample_rate)
    if len(x) <= end:
        return x
    loud = np.nonzero(np.max(np.abs(x[end:]), axis=1) > 10 ** (floor_db / 20))[0]
    keep = end + (int(loud[-1]) + 1 if len(loud) else 0)
    return x[:keep]


def render_mix(doc: ProjectDoc, sources: Mapping[uuid.UUID, np.ndarray]) -> np.ndarray:
    rate, frames = doc.sample_rate, frames_for(doc)
    mix = np.zeros((frames, 2), dtype=np.float32)
    for track in audible(doc):
        mix += render_track(track, sources, rate, frames)
    mix *= db(doc.master.volume_db)
    if doc.master.limiter:
        mix = peak_limit(mix, rate, doc.master.ceiling_db)
    return trim_tail(mix.astype(np.float32), doc)


def load_sources(
    doc: ProjectDoc, decoded: Mapping[uuid.UUID, Audio]
) -> dict[uuid.UUID, np.ndarray]:
    return {k: to_rate(a, doc.sample_rate) for k, a in decoded.items()}
