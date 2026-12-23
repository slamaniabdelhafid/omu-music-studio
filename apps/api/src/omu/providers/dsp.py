"""Real audio analysis and processing on this PC's CPU (D-055): AUDIO_DSP_PROVIDER=native.

- Analysis: tempo (onset autocorrelation), key (chroma vs Krumhansl-Kessler profiles), integrated
  loudness (pyloudnorm, ITU-R BS.1770-4), true peak (4x oversampling), spectral balance, crest
  factor, stereo width, and coarse section boundaries.
- Mixing is bus processing on the chosen full take (EQ, glue compression, width, a touch of
  space): ACE-Step returns one mixed take, and re-separating it to remix stems would add
  artefacts (PROJECT_REPORT 9.3).
- Mastering normalizes to a loudness target under a true-peak ceiling.

Libraries: librosa (ISC), pyloudnorm (MIT), pedalboard (GPL-3.0: fine for private and
server-side use, revisit before any distribution, D-055), scipy (BSD-3), soundfile (BSD-3).
All work is CPU-bound and synchronous; the async wrappers run it in a thread.
"""

from __future__ import annotations

import asyncio
import io
import math
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import pedalboard as pb
import pyloudnorm
import soundfile as sf
from pedalboard import Pedalboard  # type: ignore[attr-defined]
from scipy.signal import resample_poly

from omu.providers.audio import AudioFeatures, BusSettings, ProcessedAudio

ANALYSIS_SR = 22_050
TEMPO_HOP = 128  # ~172 onset frames/s: about +-0.5 BPM resolution near 120 BPM before interpolation
_NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# Krumhansl-Kessler key profiles (major, minor), tonic first.
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


# --- Decoding ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Audio:
    samples: np.ndarray  # float32, shape (frames, channels)
    rate: int

    @property
    def mono(self) -> np.ndarray:
        return self.samples.mean(axis=1)

    @property
    def duration_s(self) -> float:
        return float(self.samples.shape[0] / self.rate)


def decode(data: bytes) -> Audio:
    samples, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    return Audio(samples, rate)


def encode_wav(audio: Audio) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, audio.samples, audio.rate, format="WAV", subtype="PCM_24")
    return buf.getvalue()


def _for_analysis(audio: Audio) -> np.ndarray:
    mono = audio.mono
    if audio.rate == ANALYSIS_SR:
        return mono
    g = math.gcd(audio.rate, ANALYSIS_SR)
    resampled: np.ndarray = resample_poly(mono, ANALYSIS_SR // g, audio.rate // g)
    return resampled.astype(np.float32)


# --- Measurements -------------------------------------------------------------------------------


def estimate_tempo(mono: np.ndarray, sr: int = ANALYSIS_SR) -> float | None:
    """BPM from the autocorrelation of the onset envelope, weighted toward 120 BPM so the
    usual half/double-time ambiguity resolves to the common range. Measured on synthetic
    beats: within 0.1 BPM from 92 to 148 BPM; outside roughly 80-150 BPM, half, double or
    2:3 answers happen (a known limit of any tempo estimator without a beat model)."""
    import librosa  # imported lazily: it loads numba, which is slow to start

    if len(mono) < sr * 4:
        return None
    env = librosa.onset.onset_strength(y=mono, sr=sr, hop_length=TEMPO_HOP)
    env = env - env.mean()
    n = len(env)
    spectrum = np.fft.rfft(env, 2 * n)
    ac = np.fft.irfft(spectrum * np.conj(spectrum))[:n]
    if ac[0] <= 0:
        return None
    ac = ac / ac[0]
    fps = sr / TEMPO_HOP
    lags = np.arange(int(fps * 60 / 220), min(int(fps * 60 / 50) + 1, n - 1))
    if len(lags) < 3:
        return None
    bpms = 60 * fps / lags
    weight = np.exp(-0.5 * np.log2(bpms / 120) ** 2)
    lag = int(lags[int(np.argmax(ac[lags] * weight))])
    a, b, c = ac[lag - 1], ac[lag], ac[lag + 1]
    den = a - 2 * b + c
    offset = 0.5 * (a - c) / den if den else 0.0
    return round(float(60 * fps / (lag + offset)), 1)


def estimate_key(mono: np.ndarray, sr: int = ANALYSIS_SR) -> str | None:
    """ "A minor"-style key from the mean chroma, correlated against all 24 rotated profiles."""
    import librosa

    if len(mono) < sr:
        return None
    chroma = librosa.feature.chroma_cqt(y=mono, sr=sr).mean(axis=1)
    if not np.any(chroma):
        return None
    best: tuple[float, str] = (-2.0, "")
    for tonic in range(12):
        for profile, mode in ((_MAJOR, "major"), (_MINOR, "minor")):
            r = float(np.corrcoef(chroma, np.roll(profile, tonic))[0, 1])
            if r > best[0]:
                best = (r, f"{_NOTES[tonic]} {mode}")
    return best[1]


def integrated_lufs(audio: Audio) -> float | None:
    if audio.duration_s < 0.5:
        return None
    value = float(pyloudnorm.Meter(audio.rate).integrated_loudness(audio.samples))
    return None if math.isinf(value) else round(value, 2)


def true_peak_db(audio: Audio) -> float:
    """Peak of the 4x-oversampled signal in dBTP (BS.1770-4 annex 2 style)."""
    over = resample_poly(audio.samples, 4, 1, axis=0)
    peak = float(np.max(np.abs(over))) if over.size else 0.0
    return round(20 * math.log10(peak), 2) if peak > 0 else -120.0


def _band_balance(mono: np.ndarray, sr: int) -> tuple[dict[str, float], float]:
    spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono)))) ** 2
    freqs = np.fft.rfftfreq(len(mono), 1 / sr)
    total = float(spectrum.sum()) or 1.0
    bands = {"low": (20, 250), "mid": (250, 4000), "high": (4000, sr / 2)}
    out = {
        name: round(
            10
            * math.log10(max(float(spectrum[(freqs >= lo) & (freqs < hi)].sum()) / total, 1e-12)),
            1,
        )
        for name, (lo, hi) in bands.items()
    }
    centroid = float((freqs * spectrum).sum() / total)
    return out, round(centroid)


def _sections(mono: np.ndarray, sr: int) -> list[str]:
    """Coarse structure: boundaries from agglomerative clustering of chroma over time. The
    parts are unnamed: telling a verse from a chorus needs more than this (Phase 6)."""
    import librosa

    duration = len(mono) / sr
    if duration < 20:
        return []
    hop = 2048
    feats = librosa.feature.chroma_cqt(y=mono, sr=sr, hop_length=hop)
    k = int(min(8, max(2, round(duration / 25))))
    bounds = librosa.segment.agglomerative(feats, k)
    times = [*librosa.frames_to_time(bounds, sr=sr, hop_length=hop), duration]

    def clock(t: float) -> str:
        return f"{int(t // 60)}:{int(t % 60):02d}"

    return [
        f"part {i + 1} ({clock(a)}-{clock(b)})"
        for i, (a, b) in enumerate(pairwise(times))
        if b - a >= 2
    ]


def analyze_sync(data: bytes) -> AudioFeatures:
    audio = decode(data)
    mono = _for_analysis(audio)
    peak = float(np.max(np.abs(audio.samples))) if audio.samples.size else 0.0
    rms = float(np.sqrt(np.mean(audio.samples**2))) if audio.samples.size else 0.0
    bands, centroid = _band_balance(mono, ANALYSIS_SR) if len(mono) else ({}, 0)
    width = None
    if audio.samples.shape[1] == 2:
        mid = (audio.samples[:, 0] + audio.samples[:, 1]) / 2
        side = (audio.samples[:, 0] - audio.samples[:, 1]) / 2
        mid_e = float(np.mean(mid**2))
        width = round(float(np.mean(side**2)) / mid_e, 3) if mid_e > 0 else None
    return AudioFeatures(
        duration_s=round(audio.duration_s, 3),
        bpm=estimate_tempo(mono),
        key=estimate_key(mono),
        loudness_lufs=integrated_lufs(audio),
        sections=_sections(mono, ANALYSIS_SR),
        true_peak_db=true_peak_db(audio),
        crest_db=round(20 * math.log10(peak / rms), 1) if rms > 0 and peak > 0 else None,
        spectral_centroid_hz=centroid,
        band_db=bands,
        stereo_width=width,
    )


class NativeAudioAnalyzer:
    async def analyze(self, audio: bytes) -> AudioFeatures:
        return await asyncio.to_thread(analyze_sync, audio)


# --- Processing ---------------------------------------------------------------------------------


def _widen(samples: np.ndarray, width: float) -> np.ndarray:
    if samples.shape[1] != 2 or abs(width - 1.0) < 1e-3:
        return samples
    mid = (samples[:, 0] + samples[:, 1]) / 2
    side = (samples[:, 0] - samples[:, 1]) / 2 * width
    return np.stack([mid + side, mid - side], axis=1).astype(np.float32)


def mix_bus_sync(data: bytes, s: BusSettings) -> bytes:
    audio = decode(data)
    chain: list[pb.Plugin] = []
    if s.high_pass_hz:
        chain.append(pb.HighpassFilter(cutoff_frequency_hz=s.high_pass_hz))
    for band in s.eq:
        cls = {
            "low_shelf": pb.LowShelfFilter,
            "peak": pb.PeakFilter,
            "high_shelf": pb.HighShelfFilter,
        }[band.kind]
        chain.append(cls(cutoff_frequency_hz=band.freq_hz, gain_db=band.gain_db, q=band.q))
    if s.comp_ratio > 1.0:
        chain.append(
            pb.Compressor(
                threshold_db=s.comp_threshold_db,
                ratio=s.comp_ratio,
                attack_ms=s.comp_attack_ms,
                release_ms=s.comp_release_ms,
            )
        )
    if s.reverb_mix > 0:
        chain.append(pb.Reverb(room_size=0.35, wet_level=s.reverb_mix, dry_level=1.0, width=1.0))
    if s.output_gain_db:
        chain.append(pb.Gain(gain_db=s.output_gain_db))
    # pedalboard wants (channels, frames)
    processed = Pedalboard(chain)(audio.samples.T, audio.rate).T if chain else audio.samples
    out = _widen(processed.astype(np.float32), s.stereo_width)
    # Never hand the master a clipped mix: pull the bus down if it went over full scale.
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if peak > 0.98:
        out = out * (0.98 / peak)
    return encode_wav(Audio(out, audio.rate))


# pedalboard's Limiter (JUCE's) works at its threshold and then adds make-up gain of -threshold,
# capping just under 0 dBFS (measured: -10 dBFS in at a -6 dB threshold comes out at -0.25 dBFS).
# So the limiter runs at a fixed threshold with the input pre-scaled to match, and the ceiling is
# set by a gain stage after it.
LIMITER_THRESHOLD_DB = -6.0


def _limit(source: np.ndarray, rate: int, gain_db: float, ceiling_db: float) -> np.ndarray:
    """`source` raised by `gain_db` (where it isn't limited), sample peaks held near ceiling_db."""
    pre = 10 ** ((gain_db + LIMITER_THRESHOLD_DB - ceiling_db) / 20)
    chain = Pedalboard(
        [
            pb.Limiter(threshold_db=LIMITER_THRESHOLD_DB, release_ms=80.0),
            pb.Gain(gain_db=ceiling_db),
        ]
    )
    out: np.ndarray = chain((source * pre).T.astype(np.float32), rate).T
    return out.astype(np.float32)


def master_sync(data: bytes, target_lufs: float, ceiling_db: float) -> ProcessedAudio:
    """Gain to the loudness target through a limiter, iterated until the integrated loudness is
    within 0.3 LU of the target and the true peak is at or under the ceiling. If the ceiling
    can't be met at the target (a very dense mix), the ceiling wins and the loudness lands
    below the target; the measured value is returned either way."""
    audio = decode(data)
    source = audio.samples
    measured = integrated_lufs(audio)
    gain_db = (target_lufs - measured) if measured is not None else 0.0
    margin = 0.3  # the limiter caps sample peaks; true peaks between samples can sit higher
    out = source
    for _ in range(10):
        out = _limit(source, audio.rate, gain_db, ceiling_db - margin)
        candidate = Audio(out, audio.rate)
        tp = true_peak_db(candidate)
        lufs = integrated_lufs(candidate)
        if tp > ceiling_db:
            margin += tp - ceiling_db + 0.05
            continue
        if lufs is None or abs(lufs - target_lufs) <= 0.3:
            break
        gain_db += target_lufs - lufs
    final = Audio(out, audio.rate)
    # Last resort, should the loop end above the ceiling: scale down to it.
    tp = true_peak_db(final)
    if tp > ceiling_db:
        final = Audio((out * 10 ** ((ceiling_db - tp - 0.01) / 20)).astype(np.float32), audio.rate)
    return ProcessedAudio(data=encode_wav(final), loudness_lufs=integrated_lufs(final))


class NativeAudioProcessor:
    async def mix_bus(self, audio: bytes, settings: BusSettings) -> bytes:
        return await asyncio.to_thread(mix_bus_sync, audio, settings)

    async def master(
        self, audio: bytes, *, target_lufs: float, true_peak_db: float
    ) -> ProcessedAudio:
        return await asyncio.to_thread(master_sync, audio, target_lufs, true_peak_db)
