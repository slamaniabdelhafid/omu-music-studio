"""Enumerations stored as VARCHAR (not native PG enums) so adding a value needs no migration."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import Enum


def str_enum(enum_cls: type[StrEnum]) -> Enum:
    return Enum(
        enum_cls,
        native_enum=False,
        length=32,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


class Plan(StrEnum):
    FREE = "free"
    PRO = "pro"
    STUDIO = "studio"


class MemberRole(StrEnum):
    OWNER = "owner"


class SongStatus(StrEnum):
    DRAFT = "draft"
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class GenerationKind(StrEnum):
    CREATE = "create"
    REGENERATE = "regenerate"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Stage(StrEnum):
    """Pipeline stages, in execution order (see omu.pipeline)."""

    DIRECTION = "direction"
    REFERENCE_ANALYSIS = "reference_analysis"
    SAMPLE_ANALYSIS = "sample_analysis"
    BLUEPRINT = "blueprint"
    GENERATION = "generation"
    CRITIC = "critic"
    SELECTION = "selection"
    MIXING = "mixing"
    MASTERING = "mastering"


STAGE_ORDER: tuple[Stage, ...] = tuple(Stage)


class StageStatus(StrEnum):
    SUCCEEDED = "succeeded"
    SKIPPED = "skipped"  # e.g. reference analysis with no reference given
    INHERITED = "inherited"  # copied from the parent generation on regeneration
    FAILED = "failed"


class AssetKind(StrEnum):
    REFERENCE_UPLOAD = "reference_upload"
    SAMPLE_UPLOAD = "sample_upload"
    VOICE_CLIP = "voice_clip"
    CANDIDATE_AUDIO = "candidate_audio"
    STEM = "stem"
    MIX = "mix"
    MASTER = "master"
    LORA_WEIGHTS = "lora_weights"
    PREVIEW = "preview"  # small MP3 of a take, mix or master, for the player (D-053)
    HUM_UPLOAD = "hum_upload"  # a hummed or sung melody idea (OMU_CHANGES §8, D-093)
    VOICE_TAKE = "voice_take"  # the owner's vocal recorded over a guide (§7a, D-094)
    STUDIO_PROCESSED = "studio_processed"  # a processed copy of a Studio clip (D-118)
    STUDIO_EXPORT = "studio_export"  # a Studio render: the mix or one track (D-118)
    VOICE_MODEL = "voice_model"  # the owner's trained voice model, a zip (D-161)
    # Stage 8 in the owner's voice (D-162): lead_vocal, instrumental, converted_vocal
    VOICE_STEM = "voice_stem"


class AssetStatus(StrEnum):
    PENDING_UPLOAD = "pending_upload"
    READY = "ready"
    DELETED = "deleted"


class VoiceProfileStatus(StrEnum):
    DRAFT = "draft"
    TRAINING = "training"
    READY = "ready"
    FAILED = "failed"


class LedgerReason(StrEnum):
    PLAN_GRANT = "plan_grant"
    GENERATION_RESERVE = "generation_reserve"
    GENERATION_REFUND = "generation_refund"
    TRAINING_RESERVE = "training_reserve"
    TRAINING_REFUND = "training_refund"
    ADJUSTMENT = "adjustment"  # admin correction
