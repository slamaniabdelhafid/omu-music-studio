"""The Studio's data that the chat edit engine needs (OMU_CHANGES §11, D-078).

Everything is per song version and carries workspace_id, so tenancy is checked the same way as
for songs. The edit list itself is versioned JSON (`omu.edits.engine.EditList`): one row per
version, rewritten as a whole on each apply/undo/redo, never edited in place by SQL.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from omu.db.base import Base, TimestampMixin, UUIDPkMixin


class SongTrack(UUIDPkMixin, TimestampMixin, Base):
    """One lane of a version: vocal_guide | vocal_user | drums | bass | other | sample | fx.
    Today versions have none (the mix is a bus on the chosen take, D-055): stems arrive with
    separation on the GPU, then the Studio. An archived track is hidden, never deleted."""

    __tablename__ = "song_tracks"
    __table_args__ = (UniqueConstraint("song_version_id", "role"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    song_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("song_versions.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(32))
    asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MixState(UUIDPkMixin, TimestampMixin, Base):
    """A version's non-destructive edit list (versioned JSON). Gain, pan, mute and solo live
    here as ops, not as columns, so undo and snapshots cover them too."""

    __tablename__ = "mix_states"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    song_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("song_versions.id", ondelete="CASCADE"), unique=True
    )
    schema_version: Mapped[int] = mapped_column(Integer)
    edit_list: Mapped[dict[str, Any]] = mapped_column(JSONB)


class EditSnapshot(UUIDPkMixin, TimestampMixin, Base):
    """A named copy of a version's edit list, restorable at any time."""

    __tablename__ = "edit_snapshots"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    song_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("song_versions.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    edit_list: Mapped[dict[str, Any]] = mapped_column(JSONB)
