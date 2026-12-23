"""Hum ideas and voice takes on a song (D-093, D-094). Upload first (`/v1/uploads` with kind
`hum_upload` or `voice_take`), then link the finished upload here; the worker analyses it and the
row's status turns `ready` (or `failed`, with the reason)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from omu.api.deps import JobQueueDep, PrincipalDep, ProvidersDep, SessionDep
from omu.services import ideas as svc
from omu.services import songs

router = APIRouter(prefix="/v1", tags=["ideas"])


def _http(exc: Exception) -> HTTPException:
    match exc:
        case songs.NotFound():
            return HTTPException(status.HTTP_404_NOT_FOUND, f"{exc} not found")
        case songs.Conflict():
            return HTTPException(status.HTTP_409_CONFLICT, str(exc))
        case songs.InvalidInput():
            return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    raise exc


class MelodyIdeaIn(BaseModel):
    asset_id: uuid.UUID


class MelodyIdeaOut(BaseModel):
    id: uuid.UUID
    song_id: uuid.UUID
    status: str  # pending | ready | failed
    notes: list[dict[str, Any]]  # midi, name, start_s, duration_s, confidence
    key_hint: str | None
    audio_url: str | None
    preview_url: str | None  # the notes played back as plain tones: what OMU heard
    error: str | None


class VoiceTakeIn(BaseModel):
    asset_id: uuid.UUID
    version_id: uuid.UUID | None = None  # default: the latest version (D-090)


class VoiceTakeOut(BaseModel):
    id: uuid.UUID
    song_id: uuid.UUID
    version_id: uuid.UUID
    status: str
    check: dict[str, Any]  # offset_ms, confidence, level_dbfs, peak_dbfs, clipped_percent, notes
    audio_url: str | None
    error: str | None


async def _ideas_out(s: Any, storage: Any, rows: list[Any]) -> list[MelodyIdeaOut]:
    keys = await svc.asset_keys(s, [r.asset_id for r in rows] + [r.preview_asset_id for r in rows])

    def url(asset_id: uuid.UUID | None) -> str | None:
        return storage.signed_download_url(keys[asset_id]) if asset_id in keys else None

    return [
        MelodyIdeaOut(
            id=r.id,
            song_id=r.song_id,
            status=r.status,
            notes=r.notes,
            key_hint=r.key_hint,
            audio_url=url(r.asset_id),
            preview_url=url(r.preview_asset_id),
            error=r.error,
        )
        for r in rows
    ]


async def _takes_out(s: Any, storage: Any, rows: list[Any]) -> list[VoiceTakeOut]:
    keys = await svc.asset_keys(s, [r.asset_id for r in rows])
    return [
        VoiceTakeOut(
            id=r.id,
            song_id=r.song_id,
            version_id=r.song_version_id,
            status=r.status,
            check=r.check,
            audio_url=storage.signed_download_url(keys[r.asset_id]) if r.asset_id in keys else None,
            error=r.error,
        )
        for r in rows
    ]


@router.post("/songs/{song_id}/melody-ideas", status_code=status.HTTP_202_ACCEPTED)
async def add_melody_idea(
    song_id: uuid.UUID,
    body: MelodyIdeaIn,
    s: SessionDep,
    p: PrincipalDep,
    providers: ProvidersDep,
    queue: JobQueueDep,
) -> MelodyIdeaOut:
    try:
        row = await svc.add_melody_idea(s, p, queue, song_id, body.asset_id)
    except (songs.NotFound, songs.Conflict, songs.InvalidInput) as exc:
        raise _http(exc) from exc
    return (await _ideas_out(s, providers.storage, [row]))[0]


@router.get("/songs/{song_id}/melody-ideas")
async def list_melody_ideas(
    song_id: uuid.UUID, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> list[MelodyIdeaOut]:
    try:
        rows = await svc.melody_ideas(s, p, song_id)
    except songs.NotFound as exc:
        raise _http(exc) from exc
    return await _ideas_out(s, providers.storage, rows)


@router.post("/songs/{song_id}/voice-takes", status_code=status.HTTP_202_ACCEPTED)
async def add_voice_take(
    song_id: uuid.UUID,
    body: VoiceTakeIn,
    s: SessionDep,
    p: PrincipalDep,
    providers: ProvidersDep,
    queue: JobQueueDep,
) -> VoiceTakeOut:
    try:
        row = await svc.add_voice_take(s, p, queue, song_id, body.asset_id, body.version_id)
    except (songs.NotFound, songs.Conflict, songs.InvalidInput) as exc:
        raise _http(exc) from exc
    return (await _takes_out(s, providers.storage, [row]))[0]


@router.get("/songs/{song_id}/voice-takes")
async def list_voice_takes(
    song_id: uuid.UUID,
    s: SessionDep,
    p: PrincipalDep,
    providers: ProvidersDep,
    version_id: uuid.UUID | None = None,
) -> list[VoiceTakeOut]:
    try:
        rows = await svc.voice_takes(s, p, song_id, version_id)
    except songs.NotFound as exc:
        raise _http(exc) from exc
    return await _takes_out(s, providers.storage, rows)


@router.delete("/songs/{song_id}/melody-ideas/{idea_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_melody_idea(
    song_id: uuid.UUID, idea_id: uuid.UUID, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> None:
    """Delete an idea, its recording and its preview: the rows first, then the files (D-098)."""
    try:
        await svc.delete_melody_idea(s, p, providers.storage, song_id, idea_id)
    except (songs.NotFound, songs.Conflict) as exc:
        raise _http(exc) from exc


@router.delete("/songs/{song_id}/voice-takes/{take_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_voice_take(
    song_id: uuid.UUID, take_id: uuid.UUID, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> None:
    """Delete a take and its recording, refused while anything else uses it (D-098)."""
    try:
        await svc.delete_voice_take(s, p, providers.storage, song_id, take_id)
    except (songs.NotFound, songs.Conflict) as exc:
        raise _http(exc) from exc
