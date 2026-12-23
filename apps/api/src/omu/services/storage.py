"""Storage management on this machine (D-053): what the player plays, how much each song uses,
and the owner's manual "clean up unchosen takes" (preview first, then confirm).

Nothing here deletes on its own. Cleanup removes exactly the files its preview listed: the
confirm carries a signed token over that list, and if the list changed in between (a new run,
a take switch) the confirm is refused and a fresh preview is needed.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.auth.principal import Principal
from omu.db.models import Asset, Candidate, Generation, Song, SongVersion
from omu.db.models.enums import AssetKind, AssetStatus, JobStatus
from omu.providers.storage import LocalFileStorage, ObjectStorage
from omu.services import spool
from omu.services.songs import InvalidInput, NotFound

CLEANUP_TOKEN_TTL_S = 600
ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)


# --- Playback -----------------------------------------------------------------------------------


async def playback_keys(
    s: AsyncSession, workspace_id: uuid.UUID, ids: list[uuid.UUID | None]
) -> dict[uuid.UUID, str]:
    """asset id -> the storage key the player should get: the MP3 preview when there is one,
    else the file itself. Removed (or foreign) assets get nothing."""
    wanted = [i for i in ids if i is not None]
    if not wanted:
        return {}
    ready = (Asset.workspace_id == workspace_id) & (Asset.status == AssetStatus.READY)
    found = await s.execute(select(Asset.id, Asset.storage_key).where(ready, Asset.id.in_(wanted)))
    keys: dict[uuid.UUID, str] = {aid: key for aid, key in found.all()}
    previews = await s.execute(
        select(Asset.source_asset_id, Asset.storage_key).where(
            ready, Asset.kind == AssetKind.PREVIEW, Asset.source_asset_id.in_(list(keys))
        )
    )
    for source_id, key in previews.all():
        if source_id is not None:
            keys[source_id] = key
    return keys


# --- Overview -----------------------------------------------------------------------------------

KIND_GROUP = {
    AssetKind.CANDIDATE_AUDIO: "takes",
    AssetKind.STEM: "stems",
    AssetKind.MIX: "mixes",
    AssetKind.MASTER: "masters",
    AssetKind.PREVIEW: "previews",
    AssetKind.REFERENCE_UPLOAD: "uploads",
    AssetKind.SAMPLE_UPLOAD: "uploads",
    AssetKind.VOICE_CLIP: "uploads",
    AssetKind.HUM_UPLOAD: "uploads",
    AssetKind.VOICE_TAKE: "uploads",
    AssetKind.STUDIO_PROCESSED: "studio",
    AssetKind.STUDIO_EXPORT: "studio",
    AssetKind.LORA_WEIGHTS: "voice",
}


@dataclass
class SongUsage:
    song_id: uuid.UUID
    title: str
    total_bytes: int = 0
    by_group: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    unchosen_take_bytes: int = 0


@dataclass
class StorageOverview:
    total_bytes: int
    by_group: dict[str, int]
    songs: list[SongUsage]
    unattached_bytes: int  # uploads and files not tied to a song's runs
    free_bytes: int | None
    min_free_bytes: int | None
    spool_bytes: int = 0  # GPU downloads still in the spool (D-060 item 15)


async def overview(
    s: AsyncSession, p: Principal, storage: ObjectStorage, spool_dir: Path | None = None
) -> StorageOverview:
    rows = (
        await s.execute(
            select(Asset.id, Asset.kind, Asset.size_bytes, Generation.song_id)
            .outerjoin(Generation, Generation.id == Asset.generation_id)
            .where(Asset.workspace_id == p.workspace_id, Asset.status == AssetStatus.READY)
        )
    ).all()
    songs = {
        sid: SongUsage(sid, title)
        for sid, title in (
            await s.execute(select(Song.id, Song.title).where(Song.workspace_id == p.workspace_id))
        ).all()
    }
    total, unattached = 0, 0
    by_group: dict[str, int] = defaultdict(int)
    for _id, kind, size, song_id in rows:
        size = size or 0
        group = KIND_GROUP.get(kind, "other")
        total += size
        by_group[group] += size
        usage = songs.get(song_id) if song_id else None
        if usage is None:
            unattached += size
            continue
        usage.total_bytes += size
        usage.by_group[group] += size
    for usage in songs.values():
        if usage.total_bytes:
            usage.unchosen_take_bytes = sum(
                a.size_bytes or 0 for a in await _unchosen(s, p, usage.song_id)
            )
    local = storage if isinstance(storage, LocalFileStorage) else None
    return StorageOverview(
        total_bytes=total,
        by_group=dict(by_group),
        songs=sorted(songs.values(), key=lambda u: -u.total_bytes),
        unattached_bytes=unattached,
        free_bytes=local.free_bytes() if local else None,
        min_free_bytes=local.min_free_bytes if local else None,
        spool_bytes=spool.spool_bytes(spool_dir) if spool_dir else 0,
    )


# --- Clean up unchosen takes ----------------------------------------------------------------------


async def _unchosen(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> list[Asset]:
    """The audio of takes no version of the song uses, plus their previews."""
    chosen = select(SongVersion.selected_candidate_id).where(
        SongVersion.song_id == song_id, SongVersion.selected_candidate_id.is_not(None)
    )
    take_ids = select(Candidate.audio_asset_id).where(
        Candidate.generation_id.in_(select(Generation.id).where(Generation.song_id == song_id)),
        Candidate.id.not_in(chosen),
        Candidate.audio_asset_id.is_not(None),
    )
    takes = list(
        await s.scalars(
            select(Asset).where(
                Asset.workspace_id == p.workspace_id,
                Asset.status == AssetStatus.READY,
                Asset.id.in_(take_ids),
            )
        )
    )
    previews = list(
        await s.scalars(
            select(Asset).where(
                Asset.workspace_id == p.workspace_id,
                Asset.status == AssetStatus.READY,
                Asset.kind == AssetKind.PREVIEW,
                Asset.source_asset_id.in_([a.id for a in takes]),
            )
        )
    )
    return sorted(takes + previews, key=lambda a: str(a.id))


@dataclass(frozen=True)
class CleanupPreview:
    song_id: uuid.UUID
    assets: list[Asset]
    total_bytes: int
    token: str
    expires_at: int


def _mac(secret: str, song_id: uuid.UUID, ids: list[uuid.UUID], expires_at: int) -> str:
    msg = f"cleanup:{song_id}:{','.join(sorted(map(str, ids)))}:{expires_at}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


async def _owned_idle_song(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> Song:
    song = await s.scalar(
        select(Song).where(Song.id == song_id, Song.workspace_id == p.workspace_id)
    )
    if song is None:
        raise NotFound("song")
    busy = await s.scalar(
        select(Generation.id).where(Generation.song_id == song_id, Generation.status.in_(ACTIVE))
    )
    if busy is not None:
        raise InvalidInput("this song has a run in progress; clean up after it finishes")
    return song


async def cleanup_preview(
    s: AsyncSession, p: Principal, song_id: uuid.UUID, secret: str
) -> CleanupPreview:
    await _owned_idle_song(s, p, song_id)
    assets = await _unchosen(s, p, song_id)
    expires_at = int(time.time()) + CLEANUP_TOKEN_TTL_S
    token = _mac(secret, song_id, [a.id for a in assets], expires_at)
    return CleanupPreview(
        song_id, assets, sum(a.size_bytes or 0 for a in assets), f"{expires_at}.{token}", expires_at
    )


class CleanupChanged(InvalidInput):
    """The files to remove are no longer the ones the preview showed."""


async def cleanup_confirm(
    s: AsyncSession,
    p: Principal,
    storage: ObjectStorage,
    song_id: uuid.UUID,
    token: str,
    secret: str,
) -> tuple[int, int]:
    """Remove exactly what the preview listed. Returns (files removed, bytes freed)."""
    await _owned_idle_song(s, p, song_id)
    exp_text, _, mac = token.partition(".")
    if not exp_text.isdigit() or int(exp_text) < time.time():
        raise CleanupChanged("this cleanup preview has expired; preview again")
    assets = await _unchosen(s, p, song_id)
    if not hmac.compare_digest(_mac(secret, song_id, [a.id for a in assets], int(exp_text)), mac):
        raise CleanupChanged("the takes to clean up changed since the preview; preview again")
    freed = 0
    now = datetime.now(UTC).isoformat()
    for asset in assets:
        await storage.delete(asset.storage_key)
        asset.status = AssetStatus.DELETED
        asset.meta = {**asset.meta, "removed_by": "owner_cleanup_unchosen_takes", "removed_at": now}
        freed += asset.size_bytes or 0
    await s.commit()
    return len(assets), freed
