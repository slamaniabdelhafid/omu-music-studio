"""Storage overview and the manual "clean up unchosen takes" action (D-053)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status

from omu.api.deps import PrincipalDep, ProvidersDep, SessionDep, SettingsDep
from omu.api.schemas import (
    CleanupConfirmIn,
    CleanupFileOut,
    CleanupPreviewOut,
    CleanupResultOut,
    SongStorageOut,
    StorageOverviewOut,
)
from omu.services import storage as svc
from omu.services.songs import InvalidInput, NotFound

router = APIRouter(prefix="/v1", tags=["storage"])


@router.get("/storage")
async def get_storage(
    s: SessionDep, p: PrincipalDep, providers: ProvidersDep, settings: SettingsDep
) -> StorageOverviewOut:
    o = await svc.overview(s, p, providers.storage, settings.gpu_spool_dir)
    return StorageOverviewOut(
        total_bytes=o.total_bytes,
        by_group=o.by_group,
        songs=[
            SongStorageOut(
                song_id=u.song_id,
                title=u.title,
                total_bytes=u.total_bytes,
                by_group=dict(u.by_group),
                unchosen_take_bytes=u.unchosen_take_bytes,
            )
            for u in o.songs
        ],
        unattached_bytes=o.unattached_bytes,
        free_bytes=o.free_bytes,
        min_free_bytes=o.min_free_bytes,
        spool_bytes=o.spool_bytes,
    )


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, f"{exc} not found")
    if isinstance(exc, svc.CleanupChanged):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


@router.post("/songs/{song_id}/cleanup/preview")
async def preview_cleanup(
    song_id: uuid.UUID, s: SessionDep, p: PrincipalDep, settings: SettingsDep
) -> CleanupPreviewOut:
    """Step 1: list what would be removed. Nothing is deleted."""
    try:
        pv = await svc.cleanup_preview(s, p, song_id, settings.app_secret_key.get_secret_value())
    except (NotFound, InvalidInput) as exc:
        raise _http(exc) from exc
    return CleanupPreviewOut(
        song_id=pv.song_id,
        files=[
            CleanupFileOut(asset_id=a.id, kind=a.kind, size_bytes=a.size_bytes) for a in pv.assets
        ],
        total_bytes=pv.total_bytes,
        token=pv.token,
        expires_at=pv.expires_at,
    )


@router.post("/songs/{song_id}/cleanup")
async def confirm_cleanup(
    song_id: uuid.UUID,
    body: CleanupConfirmIn,
    s: SessionDep,
    p: PrincipalDep,
    providers: ProvidersDep,
    settings: SettingsDep,
) -> CleanupResultOut:
    """Step 2: remove exactly the files the preview listed (409 if that list changed)."""
    try:
        removed, freed = await svc.cleanup_confirm(
            s, p, providers.storage, song_id, body.token, settings.app_secret_key.get_secret_value()
        )
    except (NotFound, InvalidInput) as exc:
        raise _http(exc) from exc
    return CleanupResultOut(removed_files=removed, freed_bytes=freed)
