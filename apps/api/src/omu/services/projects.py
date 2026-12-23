"""Projects: workspace-scoped folders for songs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.auth.principal import Principal
from omu.db.models import Project, Song
from omu.services.songs import NotFound

_UNSET = object()


async def create_project(
    s: AsyncSession, p: Principal, *, name: str, description: str | None
) -> Project:
    project = Project(
        id=uuid.uuid4(), workspace_id=p.workspace_id, name=name.strip(), description=description
    )
    s.add(project)
    await s.commit()
    return project


async def list_projects(
    s: AsyncSession, p: Principal, *, include_archived: bool = False
) -> list[Project]:
    q = select(Project).where(Project.workspace_id == p.workspace_id)
    if not include_archived:
        q = q.where(Project.archived_at.is_(None))
    return list(await s.scalars(q.order_by(Project.updated_at.desc())))


async def get_project(s: AsyncSession, p: Principal, project_id: uuid.UUID) -> Project:
    project = await s.scalar(
        select(Project).where(Project.id == project_id, Project.workspace_id == p.workspace_id)
    )
    if project is None:
        raise NotFound("project")
    return project


async def project_songs(s: AsyncSession, p: Principal, project_id: uuid.UUID) -> list[Song]:
    return list(
        await s.scalars(
            select(Song)
            .where(Song.project_id == project_id, Song.workspace_id == p.workspace_id)
            .order_by(Song.updated_at.desc())
        )
    )


async def update_project(
    s: AsyncSession,
    p: Principal,
    project_id: uuid.UUID,
    *,
    name: str | None = None,
    description: str | object | None = _UNSET,
    archived: bool | None = None,
) -> Project:
    project = await get_project(s, p, project_id)
    if name is not None:
        project.name = name.strip()
    if description is not _UNSET:
        project.description = description  # type: ignore[assignment]
    if archived is not None:
        project.archived_at = datetime.now(UTC) if archived else None
    await s.commit()
    return project


async def delete_project(s: AsyncSession, p: Principal, project_id: uuid.UUID) -> None:
    """Deletes the folder only; its songs are kept and become unfiled (FK is SET NULL)."""
    project = await get_project(s, p, project_id)
    await s.delete(project)
    await s.commit()


async def update_song(
    s: AsyncSession,
    p: Principal,
    song_id: uuid.UUID,
    *,
    title: str | None = None,
    project_id: uuid.UUID | object | None = _UNSET,
) -> Song:
    song = await s.scalar(
        select(Song).where(Song.id == song_id, Song.workspace_id == p.workspace_id)
    )
    if song is None:
        raise NotFound("song")
    if title is not None:
        song.title = title.strip()
    if project_id is not _UNSET:
        if project_id is not None:
            await get_project(s, p, project_id)  # type: ignore[arg-type]  # ownership check
        song.project_id = project_id  # type: ignore[assignment]
    await s.commit()
    return song
