"""Melody ideas (a hum) and voice takes (the owner's vocal over a guide), OMU_CHANGES §7a, §8.

Both are analysed by the worker after upload (D-093, D-094). A voice take belongs to one song
version (D-090): like edits, it stays on the version it was recorded over.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from omu.db.base import Base, TimestampMixin, UUIDPkMixin


class MelodyIdea(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "melody_ideas"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    song_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("songs.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | ready | failed
    notes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    key_hint: Mapped[str | None] = mapped_column(String(16))
    preview_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL")
    )
    error: Mapped[str | None] = mapped_column(Text)


class VoiceTake(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "voice_takes"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    song_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("songs.id", ondelete="CASCADE"), index=True
    )
    song_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("song_versions.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | ready | failed
    # The alignment check against the version's guide (its master until stems exist).
    check: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
