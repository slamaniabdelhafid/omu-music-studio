"""OMU Studio (D-118): a song's multitrack project and the jobs run on it.

The project itself is a versioned JSON document (`omu.studio.model.ProjectDoc`): tracks, clips with
source offsets, fades, volumes, pan, effects, processing versions. It refers to audio by asset id;
the audio files are never changed (non-destructive editing). One project per song; it remembers
the version it was opened from.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from omu.db.base import Base, TimestampMixin, UUIDPkMixin


class StudioProject(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "studio_projects"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    song_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("songs.id", ondelete="CASCADE"), unique=True
    )
    # The version the project was opened from (the link to the generated song).
    source_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("song_versions.id", ondelete="SET NULL")
    )
    schema_version: Mapped[int] = mapped_column(Integer)
    # Incremented on every save: a save made from an older revision is refused (409).
    revision: Mapped[int] = mapped_column(Integer, default=1)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)


class StudioJob(UUIDPkMixin, TimestampMixin, Base):
    """A worker job on a project: process | export | separate. `result` holds the new asset ids."""

    __tablename__ = "studio_jobs"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studio_projects.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|done|failed
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
