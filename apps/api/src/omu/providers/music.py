"""Music generation provider (ACE-Step 1.5 in production)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from omu.providers.audio_utils import synth_wav, wav_duration


@dataclass(frozen=True)
class MusicRequest:
    style_tags: list[str]
    lyrics: str | None
    duration_s: float
    bpm: int
    key: str
    seed: int
    structure: list[dict[str, Any]] = field(default_factory=list)  # blueprint sections
    voice_lora_key: str | None = None  # storage key of trained LoRA weights
    language: str | None = None  # the lyrics' language code (D-126); None: the model detects it
    time_signature: str | None = None  # the blueprint's, e.g. "4/4" (sent only if enabled, D-142)
    sample_key: str | None = None
    # A <=30 s FLAC excerpt of the user's reference, only with ACESTEP_USE_REFERENCE_AUDIO (D-145)
    reference_audio: bytes | None = None


@dataclass(frozen=True)
class GeneratedAudio:
    data: bytes
    content_type: str
    duration_s: float
    seed: int
    meta: dict[str, Any] = field(default_factory=dict)


class MusicGenerator(Protocol):
    async def generate(self, request: MusicRequest) -> GeneratedAudio: ...


class MockMusicGenerator:
    """Synthesizes short placeholder audio. Duration is capped so tests stay fast; the
    returned `meta.requested_duration_s` records what a real model would have produced."""

    def __init__(self, max_seconds: float = 2.0) -> None:
        self.max_seconds = max_seconds
        self.requests: list[MusicRequest] = []

    async def generate(self, request: MusicRequest) -> GeneratedAudio:
        self.requests.append(request)
        seconds = min(request.duration_s, self.max_seconds)
        data = synth_wav(request.seed, seconds)
        return GeneratedAudio(
            data=data,
            content_type="audio/wav",
            duration_s=wav_duration(data),
            seed=request.seed,
            meta={"mock": True, "requested_duration_s": request.duration_s},
        )
