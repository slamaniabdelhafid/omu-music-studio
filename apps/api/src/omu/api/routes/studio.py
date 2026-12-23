"""OMU Studio (D-118): open a song as a multitrack project, save it, upload recordings, and queue
processing, export and separation jobs (run by the worker; poll the job until it is done)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from omu.api.deps import JobQueueDep, PrincipalDep, ProvidersDep, SessionDep, SettingsDep
from omu.db.models import StudioJob
from omu.services import songs
from omu.services import studio as svc

router = APIRouter(prefix="/v1", tags=["studio"])


def _http(exc: Exception) -> HTTPException:
    match exc:
        case songs.NotFound():
            return HTTPException(status.HTTP_404_NOT_FOUND, f"{exc} not found")
        case songs.Conflict():
            return HTTPException(status.HTTP_409_CONFLICT, str(exc))
        case songs.InvalidInput():
            return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    raise exc


class StudioAssetOut(BaseModel):
    id: uuid.UUID
    url: str
    kind: str
    duration_s: float | None
    stem_name: str | None
    separator: str | None
    label: str
    # Light copies for the Studio (D-130): a compressed preview to play and waveform peaks to
    # draw at once. Made on first request; None when storage can't make them.
    preview_url: str | None = None
    peaks_url: str | None = None


class StudioProjectOut(BaseModel):
    id: uuid.UUID
    song_id: uuid.UUID
    source_version_id: uuid.UUID | None
    current_version_id: uuid.UUID | None  # differs from source when the song has a newer version
    revision: int
    data: dict[str, Any]
    assets: dict[str, StudioAssetOut]
    stems: str  # real | mock | unknown | missing
    stems_note: str
    separation_available: bool  # a GPU session runs the separator right now


class StudioSaveIn(BaseModel):
    revision: int
    data: dict[str, Any]


class StudioJobIn(BaseModel):
    kind: str = Field(description="process | export | separate")
    params: dict[str, Any] = Field(default_factory=dict)


class StudioJobOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    kind: str
    status: str  # queued | running | done | failed
    params: dict[str, Any]
    result: dict[str, Any]
    error: str | None
    assets: dict[str, StudioAssetOut] = Field(default_factory=dict)


def _asset_out(a: svc.AssetView) -> StudioAssetOut:
    return StudioAssetOut(
        id=a.id,
        url=a.url,
        kind=a.kind,
        duration_s=a.duration_s,
        stem_name=a.stem_name,
        separator=a.separator,
        label=a.label,
        preview_url=a.preview_url,
        peaks_url=a.peaks_url,
    )


def _out(v: svc.ProjectView, separation_available: bool) -> StudioProjectOut:
    return StudioProjectOut(
        id=v.project.id,
        song_id=v.project.song_id,
        source_version_id=v.project.source_version_id,
        current_version_id=v.current_version_id,
        revision=v.project.revision,
        data=v.doc.model_dump(mode="json"),
        assets={str(k): _asset_out(a) for k, a in v.assets.items()},
        stems=v.stems,
        stems_note=v.stems_note,
        separation_available=separation_available,
    )


def _separation(settings: Any) -> bool:
    return bool(settings.separation_provider != "mock")


@router.post("/songs/{song_id}/studio")
async def open_studio(
    song_id: uuid.UUID,
    principal: PrincipalDep,
    session: SessionDep,
    providers: ProvidersDep,
    settings: SettingsDep,
) -> StudioProjectOut:
    """Open the song in the Studio: its project, created on first open from the current version."""
    try:
        view = await svc.open_project(
            session,
            principal,
            providers.storage,
            song_id,
            show_mock_stems=settings.studio_mock_stem_tracks,
        )
    except (songs.NotFound, songs.Conflict, songs.InvalidInput) as exc:
        raise _http(exc) from exc
    return _out(view, _separation(settings))


@router.get("/studio/{project_id}")
async def get_studio(
    project_id: uuid.UUID,
    principal: PrincipalDep,
    session: SessionDep,
    providers: ProvidersDep,
    settings: SettingsDep,
) -> StudioProjectOut:
    try:
        view = await svc.get_project(
            session,
            principal,
            providers.storage,
            project_id,
            show_mock_stems=settings.studio_mock_stem_tracks,
        )
    except songs.NotFound as exc:
        raise _http(exc) from exc
    return _out(view, _separation(settings))


@router.put("/studio/{project_id}")
async def save_studio(
    project_id: uuid.UUID,
    body: StudioSaveIn,
    principal: PrincipalDep,
    session: SessionDep,
    providers: ProvidersDep,
    settings: SettingsDep,
) -> StudioProjectOut:
    try:
        view = await svc.save_project(
            session,
            principal,
            providers.storage,
            project_id,
            revision=body.revision,
            data=body.data,
        )
    except (songs.NotFound, songs.Conflict, songs.InvalidInput) as exc:
        raise _http(exc) from exc
    return _out(view, _separation(settings))


@router.put("/studio/{project_id}/recordings", status_code=status.HTTP_201_CREATED)
async def upload_recording(
    project_id: uuid.UUID,
    request: Request,
    principal: PrincipalDep,
    session: SessionDep,
    providers: ProvidersDep,
    take: int | None = None,
) -> StudioAssetOut:
    """The raw WAV (or FLAC) of a take recorded in the Studio, as the request body."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > svc.MAX_RECORDING_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "the recording is too large")
    try:
        view = await svc.add_recording(
            session, principal, providers.storage, project_id, bytes(data), take=take
        )
    except (songs.NotFound, songs.InvalidInput) as exc:
        raise _http(exc) from exc
    return _asset_out(view)


async def _job_out(job: StudioJob, session: Any, principal: Any, providers: Any) -> StudioJobOut:
    ids = {uuid.UUID(v) for v in _asset_ids(job.result)}
    views = await svc.asset_views(session, principal, providers.storage, ids)
    return StudioJobOut(
        id=job.id,
        project_id=job.project_id,
        kind=job.kind,
        status=job.status,
        params=job.params,
        result=job.result,
        error=job.error,
        assets={str(k): _asset_out(a) for k, a in views.items()},
    )


def _asset_ids(result: dict[str, Any]) -> list[str]:
    out = []
    for key in ("asset_id", "mix_asset_id"):
        if isinstance(result.get(key), str):
            out.append(result[key])
    for key in ("stems", "tracks"):
        value = result.get(key)
        if isinstance(value, dict):
            out += [v for v in value.values() if isinstance(v, str)]
    return out


@router.post("/studio/{project_id}/jobs", status_code=status.HTTP_202_ACCEPTED)
async def create_studio_job(
    project_id: uuid.UUID,
    body: StudioJobIn,
    principal: PrincipalDep,
    session: SessionDep,
    providers: ProvidersDep,
    settings: SettingsDep,
    queue: JobQueueDep,
) -> StudioJobOut:
    """process: {clip_id, operation: clean|enhance|ai_mix|ai_master}; export: {format: wav|mp3,
    stems: bool}; separate: {} (only while a GPU session runs). Works on the SAVED project."""
    try:
        job = await svc.create_job(
            session,
            principal,
            queue,
            project_id,
            kind=body.kind,
            params=body.params,
            separation_available=_separation(settings),
        )
    except (songs.NotFound, songs.Conflict, songs.InvalidInput) as exc:
        raise _http(exc) from exc
    return await _job_out(job, session, principal, providers)


@router.get("/studio/jobs/{job_id}")
async def get_studio_job(
    job_id: uuid.UUID,
    principal: PrincipalDep,
    session: SessionDep,
    providers: ProvidersDep,
) -> StudioJobOut:
    try:
        job = await svc.get_job(session, principal, job_id)
    except songs.NotFound as exc:
        raise _http(exc) from exc
    return await _job_out(job, session, principal, providers)
