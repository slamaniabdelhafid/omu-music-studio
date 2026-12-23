"""Projects, songs, pipeline runs (generations), per-stage outputs, candidates, assets.

Key invariants (see ARCHITECTURE.md "Data model"):
- A Song is stable across regenerations: each successful Generation appends a SongVersion
  and moves `Song.current_version_id`; the song id, title, and message history never fork.
- Every stage's output is persisted in `stage_outputs`, including on regeneration, where
  stages before `Generation.entry_stage` are copied from the parent with status=inherited.
- Every candidate is kept with its scores, not just the selected one.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from omu.db.base import Base, TimestampMixin, UUIDPkMixin
from omu.db.models.enums import (
    AssetKind,
    AssetStatus,
    GenerationKind,
    JobStatus,
    MessageRole,
    SongStatus,
    Stage,
    StageStatus,
    str_enum,
)


class Project(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "projects"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Song(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "songs"
    __table_args__ = (Index("ix_songs_workspace_updated", "workspace_id", "updated_at"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[SongStatus] = mapped_column(str_enum(SongStatus), default=SongStatus.DRAFT)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("song_versions.id", ondelete="SET NULL", use_alter=True)
    )

    # Conversation order is the database-assigned seq, never a clock (D-045): created_at comes
    # from clock_timestamp() on whichever connection wrote it and can tie or run backwards.
    messages: Mapped[list[SongMessage]] = relationship(
        back_populates="song", order_by="(SongMessage.seq, SongMessage.created_at)"
    )
    versions: Mapped[list[SongVersion]] = relationship(
        back_populates="song",
        foreign_keys="SongVersion.song_id",
        order_by="SongVersion.version_number",
    )


class SongMessage(UUIDPkMixin, Base):
    """Chat-style conversation on a song (initial brief + regeneration instructions)."""

    __tablename__ = "song_messages"
    __table_args__ = (Index("ix_song_messages_song_seq", "song_id", "seq"),)

    song_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"))
    # Insert order, assigned by the database (identity). The only ordering key for messages.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
    role: Mapped[MessageRole] = mapped_column(str_enum(MessageRole))
    content: Mapped[str] = mapped_column(Text)
    generation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("generations.id", ondelete="SET NULL")
    )
    # Chat edits (D-078): the router's decision, mix_edit | creative_edit | both | clarify, on
    # the reply; and what it produced: the ops applied (their batch id in the edit list), the
    # ones clamped or refused, and a proposed regeneration. Null on other messages.
    kind: Mapped[str | None] = mapped_column(String(16))
    edit_batch: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # For display and as a tie-break only; order by seq.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )

    song: Mapped[Song] = relationship(back_populates="messages")


class Generation(UUIDPkMixin, TimestampMixin, Base):
    """One pipeline run against a song (initial create or a regeneration)."""

    __tablename__ = "generations"
    __table_args__ = (
        Index("ix_generations_workspace_created", "workspace_id", "created_at"),
        Index("ix_generations_song_created", "song_id", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    song_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    kind: Mapped[GenerationKind] = mapped_column(str_enum(GenerationKind))
    parent_generation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("generations.id", ondelete="SET NULL")
    )
    entry_stage: Mapped[Stage] = mapped_column(str_enum(Stage), default=Stage.DIRECTION)
    # Validated user input (omu.pipeline.schemas.GenerationInput): prompt, lyrics, mood,
    # reference/sample asset ids, voice profile id, regeneration instruction.
    input: Mapped[dict[str, Any]] = mapped_column(JSONB)

    status: Mapped[JobStatus] = mapped_column(str_enum(JobStatus), default=JobStatus.QUEUED)
    current_stage: Mapped[Stage | None] = mapped_column(str_enum(Stage))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    credits_reserved: Mapped[int] = mapped_column(default=0)
    queue_job_id: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    stage_outputs: Mapped[list[StageOutput]] = relationship(back_populates="generation")
    candidates: Mapped[list[Candidate]] = relationship(
        back_populates="generation", order_by="Candidate.index"
    )


class StageOutput(UUIDPkMixin, TimestampMixin, Base):
    """Persisted output of one pipeline stage: brief, blueprint, critic scores, mix plan, ..."""

    __tablename__ = "stage_outputs"
    __table_args__ = (UniqueConstraint("generation_id", "stage"),)

    generation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("generations.id", ondelete="CASCADE")
    )
    stage: Mapped[Stage] = mapped_column(str_enum(Stage))
    status: Mapped[StageStatus] = mapped_column(str_enum(StageStatus))
    output: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    inherited_from_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("stage_outputs.id", ondelete="SET NULL")
    )
    # Cost/perf accounting for this stage (LLM tokens, wall time); feeds credit pricing.
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cost_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 8)
    )  # LLM spend, priced at call time
    duration_ms: Mapped[int | None]

    generation: Mapped[Generation] = relationship(back_populates="stage_outputs")


class Asset(UUIDPkMixin, TimestampMixin, Base):
    """A file in object storage. Never served directly — only via signed, expiring URLs."""

    __tablename__ = "assets"
    __table_args__ = (Index("ix_assets_workspace_kind", "workspace_id", "kind"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    kind: Mapped[AssetKind] = mapped_column(str_enum(AssetKind))
    status: Mapped[AssetStatus] = mapped_column(
        str_enum(AssetStatus), default=AssetStatus.PENDING_UPLOAD
    )
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    content_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int | None]
    duration_s: Mapped[float | None]
    sha256: Mapped[str | None] = mapped_column(String(64))
    original_filename: Mapped[str | None] = mapped_column(String(255))
    # Lineage: a stem points at the audio it was separated from; outputs point at their run.
    source_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), index=True
    )
    generation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("generations.id", ondelete="SET NULL"), index=True
    )
    stem_name: Mapped[str | None] = mapped_column(String(32))  # vocals | drums | bass | other
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class Candidate(UUIDPkMixin, TimestampMixin, Base):
    """One generated take. All candidates are kept with their critic scores (the latest
    critic run that scored them)."""

    __tablename__ = "candidates"
    __table_args__ = (UniqueConstraint("generation_id", "index"),)

    generation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("generations.id", ondelete="CASCADE")
    )
    index: Mapped[int]
    seed: Mapped[int | None]
    audio_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL")
    )
    duration_s: Mapped[float | None]
    provider_meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Critic output: per-dimension scores (0-10) + overall + rationale.
    scores: Mapped[dict[str, float]] = mapped_column(JSONB, default=dict)
    overall_score: Mapped[float | None]
    critique: Mapped[str | None] = mapped_column(Text)
    # No is_selected flag: a regeneration can re-select among a parent run's candidates, so
    # selection lives on SongVersion.selected_candidate_id and the selection StageOutput.

    generation: Mapped[Generation] = relationship(back_populates="candidates")


class SongVersion(UUIDPkMixin, TimestampMixin, Base):
    """The result of a successful generation: selected take + mix + master."""

    __tablename__ = "song_versions"
    __table_args__ = (UniqueConstraint("song_id", "version_number"),)

    song_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"))
    version_number: Mapped[int]
    generation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("generations.id", ondelete="CASCADE"), unique=True
    )
    selected_candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidates.id", ondelete="SET NULL")
    )
    mix_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL")
    )
    master_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL")
    )

    song: Mapped[Song] = relationship(back_populates="versions", foreign_keys=[song_id])
