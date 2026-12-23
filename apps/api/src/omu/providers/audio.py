"""Audio-side providers: stem separation, transcription, analysis, mix/master processing.

Analysis (tempo/key/structure/loudness) and processing (applying a mix or master plan) are
providers too, so the pipeline never imports DSP libraries directly (see DECISIONS D-010).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Protocol

from omu.providers.audio_utils import scale_wav, wav_duration

STEM_NAMES = ("vocals", "drums", "bass", "other")
_KEYS = ["C major", "A minor", "G major", "E minor", "D major", "B minor", "F major"]


def _digest_int(data: bytes) -> int:
    return int.from_bytes(hashlib.sha256(data).digest()[:4], "big")


# --- Stem separation (Demucs htdemucs_ft) -------------------------------------------------


class StemSeparator(Protocol):
    async def separate(self, audio: bytes) -> dict[str, bytes]:
        """Return stem name -> WAV bytes (vocals, drums, bass, other)."""
        ...


class MockStemSeparator:
    NAME = "mock"  # not real separation: each "stem" is the whole mix at half volume

    async def separate(self, audio: bytes) -> dict[str, bytes]:
        return {name: scale_wav(audio, 0.5) for name in STEM_NAMES}


# --- Transcription (faster-whisper) --------------------------------------------------------


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str | None


class Transcriber(Protocol):
    async def transcribe(self, audio: bytes) -> Transcript: ...


class MockTranscriber:
    async def transcribe(self, audio: bytes) -> Transcript:
        return Transcript(text="[mock transcript] la la la, hold on tonight", language="en")


# --- Analysis ------------------------------------------------------------------------------


@dataclass(frozen=True)
class AudioFeatures:
    duration_s: float
    bpm: float | None
    key: str | None
    loudness_lufs: float | None
    sections: list[str] = field(default_factory=list)
    # Measured by the native analyzer only (D-055); the mock leaves them unset.
    true_peak_db: float | None = None
    crest_db: float | None = None  # peak-to-RMS: low = dense and limited, high = dynamic
    spectral_centroid_hz: float | None = None  # brightness
    band_db: dict[str, float] = field(default_factory=dict)  # low/mid/high share, dB of total
    stereo_width: float | None = None  # side/mid energy: 0 = mono


class AudioAnalyzer(Protocol):
    async def analyze(self, audio: bytes) -> AudioFeatures: ...


class MockAudioAnalyzer:
    """Deterministic pseudo-features derived from the audio bytes' hash."""

    async def analyze(self, audio: bytes) -> AudioFeatures:
        h = _digest_int(audio)
        return AudioFeatures(
            duration_s=wav_duration(audio),
            bpm=float(80 + h % 70),
            key=_KEYS[h % len(_KEYS)],
            loudness_lufs=-14.0 - (h % 60) / 10,
            sections=["intro", "verse", "chorus", "verse", "chorus", "outro"],
        )


# --- Processing (mix / master) ---------------------------------------------------------------


@dataclass(frozen=True)
class EqBand:
    kind: str  # low_shelf | peak | high_shelf
    freq_hz: float
    gain_db: float
    q: float = 0.707


@dataclass(frozen=True)
class BusSettings:
    """Processing for the whole mix bus (D-055): the generator returns one mixed take, so the
    mix is shaped as a whole rather than rebuilt from re-separated stems."""

    high_pass_hz: float | None = None
    eq: tuple[EqBand, ...] = ()
    comp_threshold_db: float = 0.0
    comp_ratio: float = 1.0  # 1 = no compression
    comp_attack_ms: float = 30.0
    comp_release_ms: float = 200.0
    stereo_width: float = 1.0  # 1 = unchanged
    reverb_mix: float = 0.0
    output_gain_db: float = 0.0


@dataclass(frozen=True)
class ProcessedAudio:
    data: bytes
    loudness_lufs: float | None


class AudioProcessor(Protocol):
    async def mix_bus(self, audio: bytes, settings: BusSettings) -> bytes: ...

    async def master(
        self, audio: bytes, *, target_lufs: float, true_peak_db: float
    ) -> ProcessedAudio: ...


class MockAudioProcessor:
    """Not a real processor: the mix is the take with its output gain, and mastering is a
    passthrough. Exists only to exercise the pipeline's data flow."""

    async def mix_bus(self, audio: bytes, settings: BusSettings) -> bytes:
        return scale_wav(audio, 10 ** (settings.output_gain_db / 20))

    async def master(
        self, audio: bytes, *, target_lufs: float, true_peak_db: float
    ) -> ProcessedAudio:
        return ProcessedAudio(data=audio, loudness_lufs=target_lufs)
