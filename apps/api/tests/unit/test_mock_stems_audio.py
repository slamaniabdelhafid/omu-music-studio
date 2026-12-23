"""The mock separator on a real song's format (D-128): a 24-bit, 48 kHz stereo song must give
stems that are the song at half volume, not noise. Before the fix, every 24-bit WAV was read as
16-bit words and each "stem" came out as full-scale static."""

from __future__ import annotations

import asyncio
import importlib.util
import io
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from omu.providers.audio import MockStemSeparator
from omu.providers.audio_utils import scale_wav, wav_duration

_spec = importlib.util.spec_from_file_location(
    "make_song", Path(__file__).resolve().parents[2] / "scripts" / "bench" / "make_song.py"
)
assert _spec and _spec.loader
make_song = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_song)


def _wav(x: np.ndarray, rate: int, subtype: str) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, x, rate, format="WAV", subtype=subtype)
    return buf.getvalue()


def _hf_ratio(x: np.ndarray) -> float:
    """Energy of the first difference over energy: ~0.05 for this music, ~2 for white noise."""
    d = np.diff(x[:, 0])
    return float((d**2).mean() / max(float((x[:, 0] ** 2).mean()), 1e-12))


@pytest.mark.parametrize("subtype", ["PCM_16", "PCM_24", "PCM_32", "FLOAT"])
def test_mock_stems_are_the_song_at_half_volume_in_every_format(subtype: str) -> None:
    rate = 48000
    song = make_song.song(seconds=6, rate=rate)
    data = _wav(song, rate, subtype)
    stems = asyncio.run(MockStemSeparator().separate(data))
    assert set(stems) == {"vocals", "drums", "bass", "other"}
    for body in stems.values():
        info = sf.info(io.BytesIO(body))
        assert (info.samplerate, info.channels, info.subtype) == (rate, 2, subtype)
        y, _ = sf.read(io.BytesIO(body), always_2d=True)
        assert np.isfinite(y).all()
        assert np.abs(y - song * 0.5).max() < 1e-3  # the song at half volume, sample for sample
        assert _hf_ratio(y) == pytest.approx(_hf_ratio(song), rel=0.05)  # not noise


def test_scale_wav_clips_pcm_and_reports_duration() -> None:
    x = np.concatenate([np.full((2400, 1), 0.8), np.full((2400, 1), -0.8)])
    out = scale_wav(_wav(x, 48000, "PCM_24"), 2.0)
    y, _ = sf.read(io.BytesIO(out), always_2d=True)
    # Saturates at full scale on both sides; a wrap-around would flip the sign.
    assert y[:2400].min() > 0.99 and y[2400:].max() < -0.99
    assert wav_duration(out) == pytest.approx(0.1)
    assert wav_duration(_wav(x, 48000, "FLOAT")) == pytest.approx(0.1)
