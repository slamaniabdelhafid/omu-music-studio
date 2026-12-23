"""Library management: projects, song metadata, and user audio uploads."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status

from omu.api.deps import PrincipalDep, ProvidersDep, SessionDep
from omu.api.schemas import (
    AssetOut,
    CreateProjectIn,
    ProjectDetailOut,
    ProjectOut,
    SongSummaryOut,
    StartUploadIn,
    StartUploadOut,
    UpdateProjectIn,
    UpdateSongIn,
    UploadTargetOut,
)
from omu.db.models.enums import AssetKind
from omu.services import projects as proj
from omu.services import uploads as up
from omu.services.songs import Conflict, InvalidInput, NotFound

router = APIRouter(prefix="/v1", tags=["library"])


def _not_found(exc: NotFound) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"{exc} not found")


def _invalid(exc: InvalidInput) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


# --- Projects -----------------------------------------------------------------------------


@router.post("/projects", status_code=status.HTTP_201_CREATED)
async def create_project(body: CreateProjectIn, s: SessionDep, p: PrincipalDep) -> ProjectOut:
    project = await proj.create_project(s, p, name=body.name, description=body.description)
    return ProjectOut.model_validate(project)


@router.get("/projects")
async def list_projects(
    s: SessionDep, p: PrincipalDep, include_archived: bool = False
) -> list[ProjectOut]:
    rows = await proj.list_projects(s, p, include_archived=include_archived)
    return [ProjectOut.model_validate(x) for x in rows]


@router.get("/projects/{project_id}")
async def get_project(project_id: uuid.UUID, s: SessionDep, p: PrincipalDep) -> ProjectDetailOut:
    try:
        project = await proj.get_project(s, p, project_id)
    except NotFound as exc:
        raise _not_found(exc) from exc
    songs = await proj.project_songs(s, p, project_id)
    return ProjectDetailOut(
        **ProjectOut.model_validate(project).model_dump(),
        songs=[SongSummaryOut.model_validate(x) for x in songs],
    )


@router.patch("/projects/{project_id}")
async def update_project(
    project_id: uuid.UUID, body: UpdateProjectIn, s: SessionDep, p: PrincipalDep
) -> ProjectOut:
    fields = body.model_dump(exclude_unset=True)
    try:
        project = await proj.update_project(s, p, project_id, **fields)
    except NotFound as exc:
        raise _not_found(exc) from exc
    return ProjectOut.model_validate(project)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: uuid.UUID, s: SessionDep, p: PrincipalDep) -> Response:
    try:
        await proj.delete_project(s, p, project_id)
    except NotFound as exc:
        raise _not_found(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/songs/{song_id}")
async def update_song(
    song_id: uuid.UUID, body: UpdateSongIn, s: SessionDep, p: PrincipalDep
) -> SongSummaryOut:
    try:
        song = await proj.update_song(s, p, song_id, **body.model_dump(exclude_unset=True))
    except NotFound as exc:
        raise _not_found(exc) from exc
    return SongSummaryOut.model_validate(song)


# --- Uploads ------------------------------------------------------------------------------


@router.post("/uploads", status_code=status.HTTP_201_CREATED)
async def start_upload(
    body: StartUploadIn, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> StartUploadOut:
    try:
        started = await up.start_upload(
            s,
            p,
            providers.storage,
            kind=body.kind,
            filename=body.filename,
            content_type=body.content_type,
            size_bytes=body.size_bytes,
        )
    except InvalidInput as exc:
        raise _invalid(exc) from exc
    t = started.target
    return StartUploadOut(
        asset=AssetOut.model_validate(started.asset),
        upload=UploadTargetOut(
            url=t.url, method=t.method, headers=t.headers, expires_at=t.expires_at
        ),
    )


@router.post("/uploads/{asset_id}/complete")
async def complete_upload(
    asset_id: uuid.UUID, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> AssetOut:
    try:
        asset = await up.complete_upload(s, p, providers.storage, asset_id)
    except NotFound as exc:
        raise _not_found(exc) from exc
    except InvalidInput as exc:
        raise _invalid(exc) from exc
    return AssetOut.model_validate(asset)


@router.get("/uploads")
async def list_uploads(
    s: SessionDep,
    p: PrincipalDep,
    kind: Annotated[AssetKind | None, Query()] = None,
) -> list[AssetOut]:
    if kind is not None and kind not in up.UPLOAD_KINDS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "not an upload kind")
    return [AssetOut.model_validate(a) for a in await up.list_uploads(s, p, kind)]


@router.delete("/uploads/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_upload(
    asset_id: uuid.UUID, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> Response:
    try:
        await up.delete_upload(s, p, providers.storage, asset_id)
    except NotFound as exc:
        raise _not_found(exc) from exc
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
