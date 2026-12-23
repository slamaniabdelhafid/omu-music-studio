"""Typed contracts for pipeline inputs and every stage's output.

These are what get persisted in `stage_outputs.output` (as JSON) and what LLM-backed agents
must return, so they double as the structured-output schemas for the LLM provider.
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from omu.db.models.enums import Stage

_NULL_TEXT = frozenset({"", "null", "none", "n/a", "na", "nil", "-"})


def _null_text(value: Any) -> Any:
    """Models sometimes write the word "null" instead of a JSON null (seen from
    deepseek-v4-pro, D-051); in an optional text field it means "no value"."""
    if isinstance(value, str) and value.strip().lower() in _NULL_TEXT:
        return None
    return value


OptionalText = Annotated[str | None, BeforeValidator(_null_text)]

ADJUSTMENTS_NOTE = "Leave empty. OMU records here any correction it applies to this plan."

# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


class MoodControls(BaseModel):
    """The Create Song mood/vibe panel: a 2D valence x energy pad plus extra axes."""

    model_config = ConfigDict(extra="forbid")

    valence: float = Field(0.0, ge=-1, le=1, description="-1 dark/sad ... +1 bright/happy")
    energy: float = Field(0.0, ge=-1, le=1, description="-1 calm ... +1 intense")
    texture: float = Field(0.0, ge=-1, le=1, description="-1 organic/acoustic ... +1 synthetic")
    tags: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, tags: list[str]) -> list[str]:
        cleaned = [t.strip()[:40] for t in tags if t.strip()]
        return list(dict.fromkeys(cleaned))


class GenerationInput(BaseModel):
    """Everything the user supplied for one run. Validated before it reaches any prompt."""

    model_config = ConfigDict(extra="forbid")

    # Required, except in Inspire mode, where the reference songs give the style (D-150).
    prompt: str = Field("", max_length=2000)
    lyrics: str | None = Field(None, max_length=6000)
    # The lyrics' language for the singer (ACE-Step's `vocal_language`, D-126); None: let it detect.
    language: str | None = Field(None, max_length=8)
    mood: MoodControls | None = None
    reference_asset_ids: list[uuid.UUID] = Field(default_factory=list, max_length=3)
    sample_asset_id: uuid.UUID | None = None
    voice_profile_id: uuid.UUID | None = None
    target_duration_s: int = Field(150, ge=20, le=360)
    # Takes for this song (D-126): at least 2 (never collapsed to one), at most the server's
    # CANDIDATES_PER_GENERATION, which stays the ceiling on GPU spend. None: the server's number.
    takes: int | None = Field(None, ge=2, le=8)
    # Regeneration only
    instruction: str | None = Field(None, max_length=1000)

    @field_validator("language")
    @classmethod
    def _language(cls, v: str | None) -> str | None:
        from omu.languages import VOCAL_LANGUAGES

        if v is None or not v.strip():
            return None
        code = v.strip().lower()
        if code not in VOCAL_LANGUAGES:
            raise ValueError(f"unknown vocal language {v!r}; use a code such as pt, fr, en, ar")
        return code

    preferred_candidate_index: int | None = Field(None, ge=0)
    # Freer generation (D-148 to D-150). All off by default: then nothing changes.
    auto_mood: bool = False  # no mood pad, no energy curve, a short free caption for the model
    auto_length: bool = False  # the plan's own length, not the slider's, at most 240 s (D-153)
    inspire: bool = False  # the caption and a 30 s excerpt come from the reference songs
    inspire_reference_index: int | None = Field(None, ge=0)  # the audio reference; None: the first

    @model_validator(mode="after")
    def _modes(self) -> GenerationInput:
        if not self.inspire:
            if not self.prompt.strip() and self.instruction is None:
                raise ValueError("a description of the song is required (or use Inspire mode)")
            return self
        if not (self.lyrics or "").strip():
            raise ValueError("Inspire mode needs lyrics")
        if not self.reference_asset_ids:
            raise ValueError("Inspire mode needs at least one reference song")
        index = self.inspire_reference_index
        if index is not None and index >= len(self.reference_asset_ids):
            raise ValueError("inspire_reference_index is not one of the reference songs")
        return self


# ---------------------------------------------------------------------------
# Stage outputs
# ---------------------------------------------------------------------------


class CreativeBrief(BaseModel):
    """Direction agent output."""

    genre: str
    subgenres: list[str] = Field(default_factory=list)
    mood_descriptors: list[str]
    tempo_min: int = Field(ge=40, le=220)
    tempo_max: int = Field(ge=40, le=220)
    key_preference: OptionalText = None
    structure_preferences: list[str] = Field(default_factory=list)
    vocal_style: OptionalText = Field(None, description="None means instrumental")
    instrumentation: list[str] = Field(default_factory=list)
    references_to_honor: list[str] = Field(
        default_factory=list,
        description="Only references from the user's own words or the reference analysis",
    )
    production_notes: str = ""
    adjustments: list[str] = Field(default_factory=list, description=ADJUSTMENTS_NOTE)


class Section(BaseModel):
    name: str
    kind: str = Field(description="intro|verse|pre_chorus|chorus|bridge|drop|breakdown|outro")
    duration_s: float = Field(gt=0, le=180)
    energy: float = Field(ge=0, le=1)
    arrangement: str = ""
    lyrics: OptionalText = None


class Blueprint(BaseModel):
    """Blueprint agent output: the structural plan generation fills in."""

    bpm: int = Field(ge=40, le=220)
    key: str
    time_signature: str = "4/4"
    sections: list[Section] = Field(min_length=1, max_length=24)
    style_tags: list[str] = Field(description="Concise tags passed to the music model")
    arrangement_notes: str = ""
    adjustments: list[str] = Field(default_factory=list, description=ADJUSTMENTS_NOTE)

    @property
    def total_duration_s(self) -> float:
        return sum(s.duration_s for s in self.sections)


class ReferenceAnalysis(BaseModel):
    asset_id: uuid.UUID
    bpm: float | None
    key: str | None
    sections: list[str] = Field(default_factory=list)
    stem_asset_ids: dict[str, uuid.UUID] = Field(default_factory=dict)
    transcript: str | None = None
    style_summary: str = ""
    # Measured, in plain words: tempo, brightness, dynamics, bass, width, vocals, drums (D-150).
    traits: list[str] = Field(default_factory=list)


class ReferenceAnalysisOutput(BaseModel):
    references: list[ReferenceAnalysis]
    similar_past_songs: list[str] = Field(default_factory=list)


class SampleAnalysis(BaseModel):
    asset_id: uuid.UUID
    bpm: float | None
    key: str | None
    usable_stems: list[str]
    stem_asset_ids: dict[str, uuid.UUID] = Field(default_factory=dict)
    target_section: str
    usage_notes: str = ""


class SamplePlacement(BaseModel):
    """LLM-decided part of sample analysis."""

    usable_stems: list[str]
    target_section: str
    usage_notes: str = ""


class GeneratedCandidate(BaseModel):
    index: int
    candidate_id: uuid.UUID
    audio_asset_id: uuid.UUID
    seed: int
    duration_s: float


class GenerationOutput(BaseModel):
    candidates: list[GeneratedCandidate]
    # What the music model was given (D-148 to D-150): the caption, how it was made, and the
    # reference sent as audio, if any. Older runs have the defaults.
    caption_mode: Literal["controlled", "free", "reference"] = "controlled"
    caption: list[str] = Field(default_factory=list)
    reference_asset_id: uuid.UUID | None = None


class CandidateScore(BaseModel):
    """Critic output for one candidate (scores are 0-10)."""

    index: int
    mood_adherence: float = Field(ge=0, le=10)
    genre_adherence: float = Field(ge=0, le=10)
    reference_adherence: float | None = Field(None, ge=0, le=10)
    structural_coherence: float = Field(ge=0, le=10)
    vocal_quality: float | None = Field(None, ge=0, le=10)
    critique: str

    @property
    def dimensions(self) -> dict[str, float]:
        dims = {
            "mood_adherence": self.mood_adherence,
            "genre_adherence": self.genre_adherence,
            "reference_adherence": self.reference_adherence,
            "structural_coherence": self.structural_coherence,
            "vocal_quality": self.vocal_quality,
        }
        return {k: v for k, v in dims.items() if v is not None}

    @property
    def overall(self) -> float:
        """Mean of the applicable dimensions — computed here, never trusted from the LLM."""
        dims = self.dimensions
        return round(sum(dims.values()) / len(dims), 3)


class LyricAccuracy(BaseModel):
    """Measured in code (D-143): the transcript of one take against the intended lyrics."""

    index: int
    rate: float | None = Field(None, description="Word (or character) error rate; 0 = all heard")
    unit: Literal["word", "character"] = "word"
    reference_length: int = 0


class CriticOutput(BaseModel):
    scores: list[CandidateScore]
    lyric_accuracy: list[LyricAccuracy] = Field(
        default_factory=list, description="Leave empty. OMU measures this in code."
    )
    pass_mark: float | None = Field(None, description="Leave empty. OMU records its setting here.")
    best_below_pass_mark: bool | None = Field(
        None, description="Leave empty. OMU records here whether the best take is below the mark."
    )


class SelectionReason(StrEnum):
    TOP_SCORE = "top_score"
    USER_CHOICE = "user_choice"
    NEXT_BEST = "next_best"  # e.g. "swap the take" on regeneration


class SelectionOutput(BaseModel):
    selected_index: int
    reason: SelectionReason
    ranking: list[int] = Field(description="Candidate indices, best first")


class StemMix(BaseModel):
    """Legacy (before D-055): a per-stem mix setting. Kept so older stored plans still load."""

    stem: str
    gain_db: float = Field(ge=-24, le=12)
    pan: float = Field(0.0, ge=-1, le=1)
    eq: str = ""
    compression: str = ""
    reverb_send: float = Field(0.0, ge=0, le=1)


class EqMove(BaseModel):
    kind: Literal["low_shelf", "peak", "high_shelf"]
    freq_hz: float = Field(ge=30, le=16000)
    gain_db: float = Field(ge=-6, le=6)
    q: float = Field(0.707, ge=0.3, le=4)
    why: str = ""


class BusCompression(BaseModel):
    threshold_db: float = Field(-18.0, ge=-30, le=0)
    ratio: float = Field(2.0, ge=1, le=4)
    attack_ms: float = Field(30.0, ge=1, le=100)
    release_ms: float = Field(200.0, ge=30, le=1000)


class MixPlan(BaseModel):
    """Mixing agent's plan (LLM), applied to the whole mix bus by the audio processor (D-055):
    the generator returns one mixed take, so the mix is shaped as a whole."""

    high_pass_hz: float | None = Field(None, ge=20, le=120)
    eq: list[EqMove] = Field(default_factory=list, max_length=4)
    compression: BusCompression | None = None
    stereo_width: float = Field(1.0, ge=0.8, le=1.3, description="1 = unchanged")
    reverb_mix: float = Field(0.0, ge=0, le=0.25)
    bus_notes: str = Field("", description="One or two sentences on what the mix does and why")
    stems: list[StemMix] = Field(
        default_factory=list, description="Legacy; leave empty (per-stem plans are not used)"
    )


# Shown wherever a song sung in the owner's converted voice is played or downloaded (owner's
# wording, 2026-12-09).
VOICE_DISCLOSURE = "Vocals: AI-converted to the owner's own voice. Music: AI-generated."
# A test converter (mock, or the GPU service's stub) left the AI vocal unchanged: never claim the
# owner's voice for it.
TEST_DISCLOSURE = "Test run: the vocal was not converted (test converter). Music: AI-generated."


class VoiceRecord(BaseModel):
    """How the vocal became the owner's voice (D-162): which model, which tools, which settings,
    and every intermediate file, so the result can be checked and redone."""

    voice_profile_id: uuid.UUID
    converter: str
    separator: str
    settings: dict[str, Any] = Field(default_factory=dict)
    model_asset_id: uuid.UUID | None = None
    target_asset_id: uuid.UUID | None = None
    original_vocal_asset_id: uuid.UUID
    instrumental_asset_id: uuid.UUID
    converted_vocal_asset_id: uuid.UUID
    converter_report: dict[str, Any] = Field(default_factory=dict)
    cleanup: dict[str, Any] = Field(default_factory=dict)  # vocal_fx.finish's report
    disclosure: str = VOICE_DISCLOSURE


class MixOutput(BaseModel):
    plan: MixPlan
    mix_asset_id: uuid.UUID
    stem_asset_ids: dict[str, uuid.UUID]
    voice: VoiceRecord | None = None  # None: the take's own AI vocal
    # The song asked for the owner's voice but kept the take: why, and what was made (D-172).
    voice_failed: str | None = None
    voice_rejected: VoiceRecord | None = None


class MasterPlan(BaseModel):
    target_lufs: float = Field(ge=-20, le=-6)
    true_peak_db: float = Field(-1.0, ge=-3, le=0)
    eq: str = ""
    notes: str = ""


class MasterOutput(BaseModel):
    plan: MasterPlan
    master_asset_id: uuid.UUID
    measured_lufs: float | None = None


class RegenerationPlan(BaseModel):
    """Router output: where a chat-style instruction re-enters the pipeline."""

    entry_stage: Stage
    rationale: str


STAGE_OUTPUT_SCHEMAS: dict[Stage, type[BaseModel]] = {
    Stage.DIRECTION: CreativeBrief,
    Stage.REFERENCE_ANALYSIS: ReferenceAnalysisOutput,
    Stage.SAMPLE_ANALYSIS: SampleAnalysis,
    Stage.BLUEPRINT: Blueprint,
    Stage.GENERATION: GenerationOutput,
    Stage.CRITIC: CriticOutput,
    Stage.SELECTION: SelectionOutput,
    Stage.MIXING: MixOutput,
    Stage.MASTERING: MasterOutput,
}
