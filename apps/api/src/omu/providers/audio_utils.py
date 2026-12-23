"""Small WAV helpers used by mock providers."""

from __future__ import annotations

import io
import math
import random
import struct
import wave

MOCK_SAMPLE_RATE = 22_050


def synth_wav(seed: int, seconds: float, sample_rate: int = MOCK_SAMPLE_RATE) -> bytes:
    """Deterministic, audible placeholder audio: a seed-dependent chord with a pulse."""
    rng = random.Random(seed)  # noqa: S311 — deterministic test audio, not crypto
    root = rng.choice([110.0, 130.81, 146.83, 164.81, 196.0])
    freqs = [root, root * 1.25, root * 1.5]
    bpm = rng.randint(80, 140)
    beat = 60.0 / bpm
    n = int(seconds * sample_rate)
    frames = bytearray()
    for i in range(n):
        t = i / sample_rate
        env = 0.4 + 0.6 * math.exp(-8 * (t % beat))
        v = sum(math.sin(2 * math.pi * f * t) for f in freqs) / len(freqs)
        frames += struct.pack("<h", int(max(-1.0, min(1.0, v * env * 0.6)) * 32767))
    return _to_wav(bytes(frames), sample_rate)


def _to_wav(pcm16: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm16)
    return buf.getvalue()


def wav_duration(data: bytes) -> float:
    """Length in seconds of a WAV of any sample format (16/24/32-bit PCM or float)."""
    import soundfile as sf

    return float(sf.info(io.BytesIO(data)).duration)


def scale_wav(data: bytes, gain: float) -> bytes:
    """Apply a linear gain to a WAV, keeping its sample format, rate and channels (used by the
    mock separator and mock processor).

    Every bit depth is decoded as what it is (D-128). This used to unpack the data as 16-bit
    words whatever the file said, so a 24-bit WAV (every real ACE-Step take is stored 24-bit)
    came out as full-scale noise: the "radio static" of the Studio's mock stems.
    """
    import numpy as np
    import soundfile as sf

    info = sf.info(io.BytesIO(data))
    samples, rate = sf.read(io.BytesIO(data), dtype="float64", always_2d=True)
    scaled = samples * gain
    if info.subtype.startswith("PCM"):
        scaled = np.clip(scaled, -1.0, 1.0)
    buf = io.BytesIO()
    sf.write(buf, scaled, rate, format="WAV", subtype=info.subtype)
    return buf.getvalue()
