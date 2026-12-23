"""Request/response models for the public API (kept separate from ORM models)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omu.config import AuthMode
from omu.db.models.enums import (
    AssetKind,
    AssetStatus,
    GenerationKind,
    JobStatus,
    LedgerReason,
    MessageRole,
    Plan,
    SongStatus,
    Stage,
    StageStatus,
)
from omu.pipeline.schemas import GenerationInput, SelectionReason


class CostsOut(BaseModel):
    """Credit prices, so the UI can show the cost before every action."""

    full_generation: int
    cheap_regeneration: int
    voice_training: int


class MeOut(BaseModel):
    user_id: uuid.UUID
    workspace_id: uuid.UUID
    plan: Plan
    credits: int
    costs: CostsOut
    takes_per_song: int  # candidates recorded per run, so the UI never hard-codes it
    # Personal mode: no credits or billing UI. Local auth: no sign-in UI (D-040, D-041).
    personal_mode: bool
    auth_mode: AuthMode


class CreateSongIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(None, max_length=200)
    project_id: uuid.UUID | None = None
    input: GenerationInput


class RegenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instruction: str | None = Field(None, min_length=1, max_length=1000)
    preferred_candidate_index: int | None = Field(None, ge=0)
    entry_stage: Stage | None = None  # from a quote; skips the router


class RegenerationQuoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instruction: str = Field(min_length=1, max_length=1000)


class RegenerationQuoteOut(BaseModel):
    entry_stage: Stage
    rationale: str
    credits: int


class ORMOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class MessageOut(ORMOut):
    id: uuid.UUID
    # Conversation order (database sequence). Order by this, never by created_at (D-045).
    seq: int
    role: MessageRole
    content: str
    generation_id: uuid.UUID | None
    created_at: datetime


class VersionOut(ORMOut):
    id: uuid.UUID
    version_number: int
    generation_id: uuid.UUID
    selected_candidate_id: uuid.UUID | None
    # How it was made: a first run, or a revision that re-entered the pipeline at entry_stage.
    kind: GenerationKind | None = None
    entry_stage: Stage | None = None
    mix_url: str | None = None
    master_url: str | None = None
    duration_s: float | None = None
    created_at: datetime


class StageStateOut(BaseModel):
    stage: Stage
    status: StageStatus


class RunSummaryOut(BaseModel):
    id: uuid.UUID
    status: JobStatus
    current_stage: Stage | None
    stages: list[StageStateOut]


class SongSummaryOut(ORMOut):
    id: uuid.UUID
    title: str
    status: SongStatus
    project_id: uuid.UUID | None
    current_version_id: uuid.UUID | None
    updated_at: datetime
    # Library-list extras (filled by GET /v1/songs).
    version_count: int = 0
    current_version_number: int | None = None
    duration_s: float | None = None
    master_url: str | None = None
    latest_run: RunSummaryOut | None = None


class SongOut(SongSummaryOut):
    messages: list[MessageOut]
    versions: list[VersionOut]
    # Most recent run (possibly still running), so the UI can follow it live.
    latest_generation_id: uuid.UUID | None = None


class StageOut(ORMOut):
    stage: Stage
    status: StageStatus
    output: dict[str, Any]
    duration_ms: int | None
    input_tokens: int | None
    output_tokens: int | None


class CandidateOut(ORMOut):
    id: uuid.UUID
    index: int
    duration_s: float | None
    scores: dict[str, float]
    overall_score: float | None
    critique: str | None
    audio_url: str | None = None  # the MP3 preview when there is one (D-053)
    audio_removed: bool = False  # its audio was removed by the owner's cleanup


class BriefOut(BaseModel):
    genre: str
    moods: list[str]
    vocal_style: str | None  # None means instrumental


class SectionOut(BaseModel):
    name: str
    kind: str
    duration_s: float
    energy: float


class SongPlanOut(BaseModel):
    bpm: int
    key: str
    time_signature: str
    sections: list[SectionOut]
    notes: str


class StemOut(BaseModel):
    stem: str
    gain_db: float
    pan: float


class MixNotesOut(BaseModel):
    notes: str
    stems: list[StemOut]


class MasterNotesOut(BaseModel):
    target_lufs: float
    measured_lufs: float | None
    notes: str


class VoiceNotesOut(BaseModel):
    """The vocal was converted to the owner's voice (D-162): show the disclosure with the song."""

    converter: str
    separator: str
    disclosure: str


class VersionDetailOut(BaseModel):
    """Why a version sounds the way it does: the takes it chose from (with the critic's
    scores), which one it used and why, and the plan, mix and master behind it."""

    id: uuid.UUID
    version_number: int
    kind: GenerationKind
    entry_stage: Stage
    created_at: datetime
    takes: list[CandidateOut]
    selected_index: int | None
    selection_reason: SelectionReason | None
    ranking: list[int]
    brief: BriefOut | None
    plan: SongPlanOut | None
    mix: MixNotesOut | None
    master: MasterNotesOut | None
    voice: VoiceNotesOut | None = None
    # The song asked for the owner's voice but kept the AI vocal: why (D-172). Shown on the song.
    voice_failed: str | None = None


class GenerationOut(ORMOut):
    id: uuid.UUID
    song_id: uuid.UUID
    kind: GenerationKind
    status: JobStatus
    entry_stage: Stage
    current_stage: Stage | None
    parent_generation_id: uuid.UUID | None
    credits_reserved: int
    error_code: str | None
    created_at: datetime
    finished_at: datetime | None


class GenerationDetailOut(GenerationOut):
    stages: list[StageOut]
    candidates: list[CandidateOut]


class SubmittedOut(BaseModel):
    song_id: uuid.UUID
    generation: GenerationOut
    note: str | None = None


# --- Library ---------------------------------------------------------------------------------


class CreateProjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(None, max_length=2000)


class UpdateProjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=2000)
    archived: bool | None = None


class ProjectOut(ORMOut):
    id: uuid.UUID
    name: str
    description: str | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ProjectDetailOut(ProjectOut):
    songs: list[SongSummaryOut]


class UpdateSongIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(None, min_length=1, max_length=200)
    project_id: uuid.UUID | None = None  # explicit null = move out of any project


class StartUploadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: AssetKind
    filename: str = Field(min_length=1, max_length=1000)
    content_type: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(gt=0)


class AssetOut(ORMOut):
    id: uuid.UUID
    kind: AssetKind
    status: AssetStatus
    content_type: str
    size_bytes: int | None
    duration_s: float | None
    original_filename: str | None
    created_at: datetime


class UploadTargetOut(BaseModel):
    url: str
    method: str
    headers: dict[str, str]
    expires_at: int


class StartUploadOut(BaseModel):
    asset: AssetOut
    upload: UploadTargetOut


# --- Billing -------------------------------------------------------------------------------


class CheckoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: Plan


class RedirectOut(BaseModel):
    url: str


class PlanOut(BaseModel):
    plan: Plan
    price_usd_month: int
    monthly_credits: int
    one_time_credits: int
    # Unused credits carry over up to this balance (0: no monthly grant to roll over).
    rollover_cap: int = 0


class SubscriptionOut(ORMOut):
    plan: Plan
    status: str
    current_period_end: datetime | None
    cancel_at_period_end: bool
    # While past_due: when the plan drops to Free if the payment still hasn't gone through.
    grace_ends_at: datetime | None = None


class LedgerEntryOut(ORMOut):
    delta: int
    reason: LedgerReason
    note: str | None
    generation_id: uuid.UUID | None
    created_at: datetime
    # What the credits paid for, when it was a song run.
    song_id: uuid.UUID | None = None
    song_title: str | None = None
    generation_kind: GenerationKind | None = None
    entry_stage: Stage | None = None


class BillingOut(BaseModel):
    plan: Plan
    credits: int
    subscription: SubscriptionOut | None
    recent_ledger: list[LedgerEntryOut]
    plans: list[PlanOut]


# --- Storage (D-053) ------------------------------------------------------------------------------


class SongStorageOut(BaseModel):
    song_id: uuid.UUID
    title: str
    total_bytes: int
    by_group: dict[str, int]  # takes | stems | mixes | masters | previews | uploads
    unchosen_take_bytes: int  # what "clean up unchosen takes" would free


class StorageOverviewOut(BaseModel):
    total_bytes: int
    by_group: dict[str, int]
    songs: list[SongStorageOut]
    unattached_bytes: int  # uploads and files not tied to a song's runs
    free_bytes: int | None  # free disk where the files live (local storage only)
    min_free_bytes: int | None  # writes are refused below this
    spool_bytes: int = 0  # GPU downloads still in data/gpu-spool (removed once stored, D-060)


class CleanupFileOut(BaseModel):
    asset_id: uuid.UUID
    kind: AssetKind
    size_bytes: int | None


class CleanupPreviewOut(BaseModel):
    song_id: uuid.UUID
    files: list[CleanupFileOut]
    total_bytes: int
    token: str  # send back to confirm; binds exactly these files
    expires_at: int


class CleanupConfirmIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class CleanupResultOut(BaseModel):
    removed_files: int
    freed_bytes: int


# --- GPU (D-059) -----------------------------------------------------------------------------


class GpuStatusOut(BaseModel):
    status: str  # running | stopped | unknown | not_configured
    detail: str | None = None
    gpu: str | None = None
    hourly_rate_usd: float | None = None
    running_for_s: int | None = None
    session_cost_usd: float | None = None
    spend_usd: float  # Phase 3 spend so far (OMU's estimate; RunPod and DeepSeek bill)
    cap_usd: float
    ask_at_usd: float
    # Stopped pods with no sourced rate: not in spend_usd, and `session start` refuses until they
    # are settled (`gpu.py reconcile`, or a rate for stopped time).
    unpriced_pods: int = 0
    idle_stop_minutes: int
    # The idle stop for the running session (D-115, 5d). idle_stop_in_s: seconds until the guard
    # stops (or terminates) the pod if nothing changes; None while a song holds it.
    idle_stop_in_s: int | None = None
    setup_grace: bool | None = None  # this session's first song hasn't finished yet
    song_holds: bool | None = None  # a song is queued or running: no idle stop
    song_running: bool | None = None  # a song is running (not only queued)
    # Seconds until the session cap; a RUNNING song may then finish for the cap grace.
    session_cap_in_s: int | None = None
    terminates: bool = False  # the guard terminates (not just stops) the pod
