"""Audio encoding for storage (D-053): takes and stems are kept as FLAC, with a small MP3 preview
for playback; everything else in the pipeline works on WAV in memory.

All of it is libsndfile through `soundfile` (libsndfile 1.2.2 reads and writes FLAC and MP3), so
there is no ffmpeg dependency. Formats libsndfile can't read (M4A/AAC, WebM) are stored as they
arrive and get no duration.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
import soundfile as sf

FLAC = "audio/flac"
MP3 = "audio/mpeg"
WAV = "audio/wav"

# libsndfile's MP3 encoder (LAME) takes a 0-1 compression level, which maps to bit-rate steps:
# measured on 48 kHz stereo at a constant bit rate, 0.5 -> 161, 0.65 -> 128, 0.7 -> 112 kbit/s.
PREVIEW_COMPRESSION = 0.65


@dataclass(frozen=True)
class AudioInfo:
    duration_s: float
    samplerate: int
    channels: int
    format: str  # libsndfile's name: "WAV", "FLAC", "MP3", "OGG"
    subtype: str  # "PCM_16", "PCM_24", "FLOAT", ...


def probe(data: bytes) -> AudioInfo | None:
    """What libsndfile reads in these bytes, or None if it can't read them."""
    try:
        info = sf.info(io.BytesIO(data))
    except (sf.LibsndfileError, RuntimeError, TypeError, ValueError):
        return None
    if info.samplerate <= 0 or info.frames < 0:
        return None
    return AudioInfo(
        duration_s=round(info.frames / info.samplerate, 3),
        samplerate=info.samplerate,
        channels=info.channels,
        format=info.format,
        subtype=info.subtype,
    )


def _read(data: bytes) -> tuple[np.ndarray, int, str]:
    samples, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    subtype = sf.info(io.BytesIO(data)).subtype
    return samples, rate, subtype


def _write(samples: np.ndarray, rate: int, fmt: str, subtype: str, **kw: object) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, samples, rate, format=fmt, subtype=subtype, **kw)
    return buf.getvalue()


def _pcm_subtype(source_subtype: str) -> str:
    """Keep 16-bit sources 16-bit; everything else (24-bit, float) is stored as 24-bit."""
    return "PCM_16" if source_subtype in ("PCM_16", "PCM_S8", "PCM_U8") else "PCM_24"


def to_flac(data: bytes) -> bytes:
    """Lossless FLAC of any libsndfile-readable audio; FLAC input is returned unchanged."""
    if data[:4] == b"fLaC":
        return data
    samples, rate, subtype = _read(data)
    return _write(samples, rate, "FLAC", _pcm_subtype(subtype))


def mp3_preview(data: bytes) -> bytes:
    """A small constant-bit-rate MP3 for the player."""
    samples, rate, _ = _read(data)
    return _write(
        samples,
        rate,
        "MP3",
        "MPEG_LAYER_III",
        bitrate_mode="CONSTANT",
        compression_level=PREVIEW_COMPRESSION,
    )


def to_wav(data: bytes) -> bytes:
    """WAV for the in-memory pipeline; WAV input is returned unchanged."""
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return data
    samples, rate, subtype = _read(data)
    return _write(samples, rate, "WAV", _pcm_subtype(subtype))
