"""FLAC/MP3/WAV conversion (D-053) and LocalFileStorage's atomic, disk-guarded writes."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from omu.audio_codec import mp3_preview, probe, to_flac, to_wav
from omu.providers.audio_utils import synth_wav
from omu.providers.storage import LocalFileStorage, StorageFull


def stereo(seconds: float = 2.0, rate: int = 48_000, subtype: str = "PCM_24") -> bytes:
    t = np.arange(int(rate * seconds)) / rate
    x = (0.3 * np.sin(2 * np.pi * 440 * t)).astype("float32")
    buf = io.BytesIO()
    sf.write(buf, np.stack([x, 0.5 * x], 1), rate, format="WAV", subtype=subtype)
    return buf.getvalue()


def samples(data: bytes) -> np.ndarray:
    return sf.read(io.BytesIO(data), dtype="int32")[0]


@pytest.mark.parametrize("subtype", ["PCM_16", "PCM_24"])
def test_flac_is_lossless_and_keeps_bit_depth(subtype: str) -> None:
    wav = stereo(subtype=subtype)
    flac = to_flac(wav)
    assert flac[:4] == b"fLaC" and len(flac) < len(wav)
    info = probe(flac)
    assert info is not None and (info.subtype, info.samplerate, info.channels) == (
        subtype,
        48_000,
        2,
    )
    assert np.array_equal(samples(flac), samples(wav))
    assert np.array_equal(samples(to_wav(flac)), samples(wav))
    assert to_flac(flac) is flac  # FLAC in, unchanged out


def test_mp3_preview_is_small_and_about_128_kbps() -> None:
    wav = stereo(seconds=10)
    mp3 = mp3_preview(wav)
    info = probe(mp3)
    assert info is not None and info.format == "MP3"
    assert info.duration_s == pytest.approx(10, abs=0.1)
    assert len(mp3) * 8 / 10 / 1000 == pytest.approx(128, rel=0.1)


def test_mock_audio_round_trips_through_flac() -> None:
    wav = synth_wav(3, 0.5)
    assert to_wav(to_flac(wav)) != b""
    assert np.array_equal(samples(to_wav(to_flac(wav))), samples(wav))


def test_probe_rejects_non_audio() -> None:
    assert probe(b"not audio at all") is None


async def test_writes_are_atomic_and_overwrite_cleanly(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path, "s", "http://t")
    await storage.put("ws/a/take.flac", b"first", "audio/flac")
    await storage.put("ws/a/take.flac", b"second", "audio/flac")
    assert await storage.get("ws/a/take.flac") == b"second"
    assert sorted(p.name for p in (tmp_path / "ws" / "a").iterdir()) == ["take.flac"]


async def test_a_write_that_would_fill_the_disk_is_refused(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path, "s", "http://t", min_free_bytes=10**18)
    with pytest.raises(StorageFull, match="LOCAL_STORAGE_MIN_FREE_GB"):
        await storage.put("ws/a/take.flac", b"x" * 100, "audio/flac")
    assert not (tmp_path / "ws" / "a" / "take.flac").exists()
    assert storage.signed_download_url("ws/a/take.flac").startswith(
        "http://t/files/ws/a/take.flac?"
    )
