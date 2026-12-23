"""Voice profiles (the owner's voice clips -> a LoRA, or a voice-conversion model) and their GPU
training jobs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Column, DateTime, ForeignKey, String, Table, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from omu.db.base import Base, TimestampMixin, UUIDPkMixin
from omu.db.models.enums import JobStatus, VoiceProfileStatus, str_enum

voice_profile_clips = Table(
    "voice_profile_clips",
    Base.metadata,
    Column(
        "voice_profile_id",
        ForeignKey("voice_profiles.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("asset_id", ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True),
)


class VoiceProfile(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "voice_profiles"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[VoiceProfileStatus] = mapped_column(
        str_enum(VoiceProfileStatus), default=VoiceProfileStatus.DRAFT
    )
    lora_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL")
    )
    # Voice conversion (D-161, D-162). converter set: stage 8 sings the vocal in this voice.
    converter: Mapped[str | None] = mapped_column(String(32))  # applio | seedvc | yingmusic
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    model_asset_id: Mapped[uuid.UUID | None] = mapped_column(  # a voice_model zip
        ForeignKey("assets.id", ondelete="SET NULL")
    )
    target_asset_id: Mapped[uuid.UUID | None] = mapped_column(  # a clip of the owner's voice
        ForeignKey("assets.id", ondelete="SET NULL")
    )


class TrainingJob(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "training_jobs"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    voice_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("voice_profiles.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[JobStatus] = mapped_column(str_enum(JobStatus), default=JobStatus.QUEUED)
    queue_job_id: Mapped[str | None] = mapped_column(String(128))
    external_job_id: Mapped[str | None] = mapped_column(String(128))  # id on the GPU host
    credits_reserved: Mapped[int] = mapped_column(default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
