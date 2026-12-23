"""The Studio project document, schema version 1 (D-118).

Non-destructive: clips point at audio assets with a source offset and a length; nothing here ever
changes an audio file. The browser holds the whole document, edits it (with undo/redo) and saves it
back as a whole; the server validates it here before storing it, and the render (`render.py`)
reads the same document, so playback and export follow one model.

Times are in seconds, volumes in dB, pan in -1 (left) .. +1 (right).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = 1
MAX_TRACKS = 32
MAX_CLIPS_PER_TRACK = 400
MAX_SECONDS = 20 * 60  # an arrangement longer than 20 minutes is refused

TrackKind = Literal["mix", "instrumental", "ai_vocal", "vocal", "other"]
EffectType = Literal["eq", "compressor", "reverb", "delay", "chorus", "gate", "deesser", "limiter"]

# Each effect's parameters: (minimum, maximum, default). Values outside are clamped on save, so a
# hand-edited or old document can't push the render into nonsense. The browser preview uses the
# same names and ranges (apps/web/src/lib/daw/effects.ts).
EFFECT_PARAMS: dict[str, dict[str, tuple[float, float, float]]] = {
    "eq": {
        "low_gain_db": (-12, 12, 0),  # low shelf, 120 Hz
        "mid_gain_db": (-12, 12, 0),  # peak, at mid_freq_hz
        "mid_freq_hz": (200, 6000, 1000),
        "high_gain_db": (-12, 12, 0),  # high shelf, 8 kHz
        "low_cut_hz": (20, 400, 20),  # high-pass; 20 = off
    },
    "compressor": {
        "threshold_db": (-60, 0, -18),
        "ratio": (1, 20, 3),
        "attack_ms": (0.1, 200, 10),
        "release_ms": (10, 1000, 120),
        "makeup_db": (0, 24, 0),
    },
    "reverb": {
        "amount": (0, 1, 0.25),  # wet level
        "room_size": (0, 1, 0.5),
        "decay": (0, 1, 0.5),  # damping inverted: longer tails as it rises
        "dry_wet": (0, 1, 0.3),
    },
    "delay": {"time_ms": (20, 2000, 375), "feedback": (0, 0.9, 0.3), "dry_wet": (0, 1, 0.25)},
    "chorus": {"rate_hz": (0.05, 5, 1), "depth": (0, 1, 0.3), "dry_wet": (0, 1, 0.4)},
    "gate": {"threshold_db": (-90, 0, -50), "release_ms": (5, 500, 100)},
    "deesser": {"frequency_hz": (3000, 10000, 6500), "amount_db": (0, 18, 6)},
    "limiter": {"ceiling_db": (-12, 0, -1), "release_ms": (1, 500, 80)},
}

Seconds = Annotated[float, Field(ge=0, le=MAX_SECONDS)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Effect(_Strict):
    id: str = Field(min_length=1, max_length=64)
    type: EffectType
    enabled: bool = True
    params: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _clamp(self) -> Effect:
        spec = EFFECT_PARAMS[self.type]
        clean: dict[str, float] = {}
        for name, (lo, hi, default) in spec.items():
            value = float(self.params.get(name, default))
            clean[name] = min(max(value, lo), hi)
        self.params = clean  # unknown names are dropped
        return self


class ProcessedVersion(_Strict):
    """A processed copy of a clip's source (Clean, Enhance, AI Mix, AI Master): a new asset, with
    the same timing as the original, so it can be crossfaded against it (intensity)."""

    id: str = Field(min_length=1, max_length=64)
    asset_id: uuid.UUID
    operation: Literal["clean", "enhance", "ai_mix", "ai_master"]
    label: str = Field(max_length=120)  # e.g. "Clean vocals (DSP)" or "AI-assisted mix"
    summary: str = Field(default="", max_length=2000)


class Clip(_Strict):
    id: str = Field(min_length=1, max_length=64)
    asset_id: uuid.UUID
    name: str = Field(default="Clip", max_length=80)
    start: Seconds  # where the clip begins on the timeline
    offset: Seconds = 0.0  # where in the source file it begins
    duration: float = Field(gt=0.005, le=MAX_SECONDS)
    gain_db: float = Field(default=0.0, ge=-60, le=12)
    fade_in: float = Field(default=0.0, ge=0, le=MAX_SECONDS)
    fade_out: float = Field(default=0.0, ge=0, le=MAX_SECONDS)
    versions: list[ProcessedVersion] = Field(default_factory=list, max_length=20)
    active_version: str | None = None  # None: the original
    intensity: float = Field(default=1.0, ge=0, le=1)  # processed vs original, when one is active
    take: int | None = Field(default=None, ge=1)  # set for a recorded take

    @model_validator(mode="after")
    def _fades_fit(self) -> Clip:
        total = self.fade_in + self.fade_out
        if total > self.duration:  # shrink both proportionally rather than refuse
            scale = self.duration / total
            self.fade_in *= scale
            self.fade_out *= scale
        if self.active_version is not None and all(
            v.id != self.active_version for v in self.versions
        ):
            self.active_version = None
        return self


class Track(_Strict):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=60)
    kind: TrackKind = "other"
    volume_db: float = Field(default=0.0, ge=-60, le=6)
    pan: float = Field(default=0.0, ge=-1, le=1)
    mute: bool = False
    solo: bool = False
    effects: list[Effect] = Field(default_factory=list, max_length=12)
    clips: list[Clip] = Field(default_factory=list, max_length=MAX_CLIPS_PER_TRACK)
    source_note: str = Field(default="", max_length=300)  # e.g. "Stem from mock separation"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("a track needs a name")
        return v


class Master(_Strict):
    volume_db: float = Field(default=0.0, ge=-60, le=6)
    limiter: bool = True
    ceiling_db: float = Field(default=-1.0, ge=-12, le=0)


class Loop(_Strict):
    enabled: bool = False
    start: Seconds = 0.0
    end: Seconds = 0.0


class ProjectDoc(_Strict):
    schema_version: Literal[1] = 1  # SCHEMA_VERSION
    title: str = Field(default="Untitled", max_length=200)
    sample_rate: Literal[44100, 48000] = 44100  # the render's rate; sources are resampled to it
    bpm: float | None = Field(default=None, ge=20, le=300)
    time_signature: tuple[int, int] = (4, 4)
    key: str | None = Field(default=None, max_length=32)
    snap: bool = True
    grid: Literal["1/1", "1/2", "1/4", "1/8", "1/16"] = "1/4"
    latency_ms: float = Field(default=0.0, ge=-500, le=500)  # recording offset (manual)
    master: Master = Field(default_factory=Master)
    loop: Loop = Field(default_factory=Loop)
    tracks: list[Track] = Field(default_factory=list, max_length=MAX_TRACKS)
    meta: dict[str, Any] = Field(default_factory=dict)  # free metadata, e.g. the origin

    @model_validator(mode="after")
    def _unique_ids(self) -> ProjectDoc:
        tracks = [t.id for t in self.tracks]
        clips = [c.id for t in self.tracks for c in t.clips]
        if len(set(tracks)) != len(tracks):
            raise ValueError("two tracks share an id")
        if len(set(clips)) != len(clips):
            raise ValueError("two clips share an id")
        return self

    def asset_ids(self) -> set[uuid.UUID]:
        out: set[uuid.UUID] = set()
        for t in self.tracks:
            for c in t.clips:
                out.add(c.asset_id)
                out.update(v.asset_id for v in c.versions)
        return out

    def end_s(self) -> float:
        return max((c.start + c.duration for t in self.tracks for c in t.clips), default=0.0)

    def find_clip(self, clip_id: str) -> tuple[Track, Clip] | None:
        for t in self.tracks:
            for c in t.clips:
                if c.id == clip_id:
                    return t, c
        return None
