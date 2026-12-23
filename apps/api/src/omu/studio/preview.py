"""Light Studio audio (D-130): for each audio file the Studio plays, a compressed copy for
listening and its waveform peaks, made once on first request and kept next to the original.

- **Preview:** Ogg Vorbis at the file's own rate and channels (about 190 kbps): a tenth or less
  of the FLAC/WAV size, and sample-aligned with the original (Vorbis carries no encoder delay
  in Ogg, so takes recorded against it line up). Playback only: export and processing always
  read the full-quality original.
- **Peaks:** the largest absolute sample of each block of `PEAK_BLOCK` frames (all channels),
  as bytes 0-255 in base64 JSON (about 16 KB for a 3-minute song). The Studio draws every
  waveform from these at once, before any audio has downloaded.

The derived files live under the original's key plus a suffix, so they are found, served and
deleted with it. Personal phase only (local disk); an S3 provider would precompute them.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json

import numpy as np
import soundfile as sf

PREVIEW_SUFFIX = ".preview.ogg"
PEAKS_SUFFIX = ".peaks.json"
SUFFIXES = (PREVIEW_SUFFIX, PEAKS_SUFFIX)
PEAK_BLOCK = 512
PREVIEW_COMPRESSION = 0.3  # libsndfile's scale: 0 = best quality; 0.3 is Vorbis quality ~0.7
_CHUNK = 4096  # frames per write: one huge write overflows libsndfile's Vorbis encoder stack

_locks: dict[str, asyncio.Lock] = {}
# At most two builds at once: the Studio asks for every file's peaks together, and each build
# is a full decode and encode (seconds of CPU for a long song).
_builds = asyncio.Semaphore(2)


def source_key(derived: str) -> str | None:
    """The original's key for a derived key, or None if `derived` isn't one."""
    for suffix in SUFFIXES:
        if derived.endswith(suffix) and len(derived) > len(suffix):
            return derived[: -len(suffix)]
    return None


def peaks_of(samples: np.ndarray, rate: int, block: int = PEAK_BLOCK) -> dict[str, object]:
    """Peaks of (frames, channels) float samples, as JSON-ready data."""
    frames = samples.shape[0]
    n = max(1, -(-frames // block))
    mono = np.abs(samples).max(axis=1) if samples.size else np.zeros(0)
    padded = np.zeros(n * block)
    padded[:frames] = mono
    peaks = np.clip(padded.reshape(n, block).max(axis=1), 0.0, 1.0)
    q = np.ceil(peaks * 255).astype(np.uint8)  # rounded up: a quiet block never draws as silence
    return {
        "rate": rate,
        "block": block,
        "frames": frames,
        "peaks": base64.b64encode(q.tobytes()).decode("ascii"),
    }


def make(data: bytes) -> tuple[bytes, bytes]:
    """(preview, peaks JSON) for any audio libsndfile reads, block by block: memory stays at a few
    MB whatever the length (a whole 10-minute file decoded at once is about 600 MB)."""
    block = PEAK_BLOCK * 128  # 65536 frames; a multiple of PEAK_BLOCK so peak blocks never split
    out = io.BytesIO()
    parts: list[np.ndarray] = []
    frames = 0
    with sf.SoundFile(io.BytesIO(data)) as src:
        rate, channels = src.samplerate, src.channels
        with sf.SoundFile(
            out,
            "w",
            rate,
            channels,
            format="OGG",
            subtype="VORBIS",
            compression_level=PREVIEW_COMPRESSION,
        ) as dst:
            for chunk in src.blocks(blocksize=block, dtype="float32", always_2d=True):
                for i in range(0, len(chunk), _CHUNK):
                    dst.write(chunk[i : i + _CHUNK])
                mono = np.abs(chunk).max(axis=1)
                n = -(-len(mono) // PEAK_BLOCK)
                padded = np.zeros(n * PEAK_BLOCK, dtype=np.float32)
                padded[: len(mono)] = mono
                parts.append(padded.reshape(n, PEAK_BLOCK).max(axis=1))
                frames += len(chunk)
    peaks = np.clip(np.concatenate(parts) if parts else np.zeros(1), 0.0, 1.0)
    q = np.ceil(peaks * 255).astype(np.uint8)
    body = {
        "rate": rate,
        "block": PEAK_BLOCK,
        "frames": frames,
        "peaks": base64.b64encode(q.tobytes()).decode("ascii"),
    }
    return out.getvalue(), json.dumps(body, separators=(",", ":")).encode()


async def ensure(storage: object, key: str) -> bool:
    """Make the derived files for `key`'s original if they're missing. False when `key` isn't a
    derived key or its original doesn't exist. One build per original at a time."""
    from omu.providers.storage import LocalFileStorage

    src = source_key(key)
    if src is None or not isinstance(storage, LocalFileStorage):
        return False
    if await storage.exists(key):
        return True
    lock = _locks.setdefault(src, asyncio.Lock())
    async with lock:
        if await storage.exists(key):
            return True
        if not await storage.exists(src):
            return False
        async with _builds:
            preview, peaks = await asyncio.to_thread(make, await storage.get(src))
        await storage.put(src + PREVIEW_SUFFIX, preview, "audio/ogg")
        await storage.put(src + PEAKS_SUFFIX, peaks, "application/json")
    _locks.pop(src, None)
    return True
