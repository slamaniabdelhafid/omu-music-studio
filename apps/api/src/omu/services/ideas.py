"""Hum ideas and voice takes: link an uploaded recording to a song, then let the worker analyse
it (D-093, D-094). Workspace-scoped like every song service: another workspace's song, version
or upload is "not found". The API only writes rows and enqueues; pitch tracking and the take
check run in the worker, so the API never loads the audio libraries (D-061).
"""

from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.auth.principal import Principal
from omu.db.models import Asset, MelodyIdea, Song, SongVersion, VoiceTake
from omu.db.models.enums import AssetKind, AssetStatus
from omu.pipeline.db_store import storage_key
from omu.providers.storage import ObjectStorage
from omu.services.songs import Conflict, InvalidInput, NotFound
from omu.worker.queue import JobQueue

MELODY_TASK = "analyze_melody"
VOICE_TASK = "check_voice_take"


async def _song(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> Song:
    song = await s.scalar(
        select(Song).where(Song.id == song_id, Song.workspace_id == p.workspace_id)
    )
    if song is None:
        raise NotFound("song")
    return song


async def _upload(s: AsyncSession, p: Principal, asset_id: uuid.UUID, kind: AssetKind) -> Asset:
    asset = await s.scalar(
        select(Asset).where(Asset.id == asset_id, Asset.workspace_id == p.workspace_id)
    )
    if asset is None:
        raise NotFound("upload")
    if asset.kind != kind:
        raise InvalidInput(f"that upload is a {asset.kind.value}, not a {kind.value}")
    if asset.status != AssetStatus.READY:
        raise InvalidInput("that upload isn't finished yet")
    return asset


async def add_melody_idea(
    s: AsyncSession, p: Principal, queue: JobQueue, song_id: uuid.UUID, asset_id: uuid.UUID
) -> MelodyIdea:
    song = await _song(s, p, song_id)
    await _upload(s, p, asset_id, AssetKind.HUM_UPLOAD)
    idea = MelodyIdea(workspace_id=p.workspace_id, song_id=song.id, asset_id=asset_id, notes=[])
    s.add(idea)
    await s.commit()
    await queue.enqueue_task(MELODY_TASK, idea.id)
    return idea


async def melody_ideas(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> list[MelodyIdea]:
    await _song(s, p, song_id)
    rows = await s.scalars(
        select(MelodyIdea)
        .where(MelodyIdea.song_id == song_id, MelodyIdea.workspace_id == p.workspace_id)
        .order_by(MelodyIdea.created_at)
    )
    return list(rows)


async def add_voice_take(
    s: AsyncSession,
    p: Principal,
    queue: JobQueue,
    song_id: uuid.UUID,
    asset_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
) -> VoiceTake:
    """A take belongs to one version: the one given, or the latest (D-090)."""
    song = await _song(s, p, song_id)
    version_id = version_id or song.current_version_id
    if version_id is None:
        raise Conflict("this song has no finished version to record over yet")
    version = await s.scalar(
        select(SongVersion).where(SongVersion.id == version_id, SongVersion.song_id == song.id)
    )
    if version is None:
        raise NotFound("version")
    await _upload(s, p, asset_id, AssetKind.VOICE_TAKE)
    take = VoiceTake(
        workspace_id=p.workspace_id,
        song_id=song.id,
        song_version_id=version.id,
        asset_id=asset_id,
        check={},
    )
    s.add(take)
    await s.commit()
    await queue.enqueue_task(VOICE_TASK, take.id)
    return take


async def voice_takes(
    s: AsyncSession, p: Principal, song_id: uuid.UUID, version_id: uuid.UUID | None = None
) -> list[VoiceTake]:
    await _song(s, p, song_id)
    q = select(VoiceTake).where(
        VoiceTake.song_id == song_id, VoiceTake.workspace_id == p.workspace_id
    )
    if version_id is not None:
        q = q.where(VoiceTake.song_version_id == version_id)
    return list(await s.scalars(q.order_by(VoiceTake.created_at)))


async def asset_keys(s: AsyncSession, ids: list[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = [i for i in ids if i is not None]
    if not wanted:
        return {}
    rows = await s.execute(
        select(Asset.id, Asset.storage_key).where(
            Asset.id.in_(wanted), Asset.status == AssetStatus.READY
        )
    )
    return {r.id: r.storage_key for r in rows}


# --- worker side ------------------------------------------------------------------------------


async def analyze_melody(s: AsyncSession, storage: ObjectStorage, idea_id: uuid.UUID) -> str:
    """Track the hum into notes, guess a key, store a plain-tone preview (D-093)."""
    from omu.melody import SR, key_guess, preview, track_notes
    from omu.providers.dsp import _for_analysis, decode
    from omu.testaudio import wav_bytes

    idea = await s.get(MelodyIdea, idea_id)
    if idea is None or idea.status != "pending":
        return "skipped"
    asset = await s.get(Asset, idea.asset_id)
    try:
        assert asset is not None
        mono = _for_analysis(decode(await storage.get(asset.storage_key)))
        notes = track_notes(mono, SR)
        idea.notes = [n.to_json() for n in notes]
        idea.key_hint = key_guess(notes)
        if notes:
            data = wav_bytes(preview(notes, SR), SR)
            preview_id = uuid.uuid4()
            key = storage_key(idea.workspace_id, AssetKind.PREVIEW, preview_id, "audio/wav")
            await storage.put(key, data, "audio/wav")
            s.add(
                Asset(
                    id=preview_id,
                    workspace_id=idea.workspace_id,
                    kind=AssetKind.PREVIEW,
                    status=AssetStatus.READY,
                    storage_key=key,
                    content_type="audio/wav",
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    source_asset_id=asset.id,
                    meta={"of": "melody_idea"},
                )
            )
            await s.flush()
            idea.preview_asset_id = preview_id
        idea.status = "ready"
    except Exception as exc:  # the row says what failed; the job never leaves it pending
        idea.status, idea.error = "failed", f"couldn't read the melody: {exc}"[:500]
    await s.commit()
    return idea.status


async def check_voice_take(s: AsyncSession, storage: ObjectStorage, take_id: uuid.UUID) -> str:
    """Line the take up with its version's guide (the master until stems exist) (D-094)."""
    from omu.providers.dsp import ANALYSIS_SR, _for_analysis, decode
    from omu.voice import check_take

    take = await s.get(VoiceTake, take_id)
    if take is None or take.status != "pending":
        return "skipped"
    try:
        version = await s.get(SongVersion, take.song_version_id)
        if version is None or version.master_asset_id is None:
            raise ValueError("the version has no master to use as the guide")
        guide_asset = await s.get(Asset, version.master_asset_id)
        take_asset = await s.get(Asset, take.asset_id)
        assert guide_asset is not None and take_asset is not None
        guide = _for_analysis(decode(await storage.get(guide_asset.storage_key)))
        mono = _for_analysis(decode(await storage.get(take_asset.storage_key)))
        take.check = check_take(mono, guide, ANALYSIS_SR).to_json()
        take.status = "ready"
    except Exception as exc:
        take.status, take.error = "failed", f"couldn't check the take: {exc}"[:500]
    await s.commit()
    return take.status


# --- delete -----------------------------------------------------------------------------------


async def _users_of(s: AsyncSession, asset_id: uuid.UUID, *, except_row: uuid.UUID) -> list[str]:
    """What else still uses this recording; a delete is refused while anything does (D-098)."""
    from omu.db.models import SongTrack

    found = []
    if await s.scalar(
        select(SongTrack.id).where(SongTrack.asset_id == asset_id, SongTrack.archived_at.is_(None))
    ):
        found.append("a track of a song version")
    other_take = select(VoiceTake.id).where(
        VoiceTake.asset_id == asset_id, VoiceTake.id != except_row
    )
    other_idea = select(MelodyIdea.id).where(
        MelodyIdea.asset_id == asset_id, MelodyIdea.id != except_row
    )
    if await s.scalar(other_take) or await s.scalar(other_idea):
        found.append("another take or idea")
    derived = await s.scalar(
        select(Asset.id).where(Asset.source_asset_id == asset_id, Asset.kind != AssetKind.PREVIEW)
    )
    if derived:
        found.append("a file made from it")
    return found


async def _delete_assets(
    s: AsyncSession, storage: ObjectStorage, asset_ids: list[uuid.UUID | None]
) -> list[str]:
    """Remove the asset rows in the caller's transaction and return their storage keys. The
    files are deleted only after the commit, so a failed commit never leaves a row pointing at a
    missing file."""
    keys = []
    for asset_id in asset_ids:
        if asset_id is None:
            continue
        asset = await s.get(Asset, asset_id)
        if asset is not None:
            keys.append(asset.storage_key)
            await s.delete(asset)
    return keys


async def _remove_files(storage: ObjectStorage, keys: list[str]) -> None:
    from omu.observability import get_logger

    for key in keys:
        try:
            await storage.delete(key)
        except Exception as exc:  # the row is gone; the orphan sweep reports what's left (D-053)
            get_logger(__name__).warning("ideas.file_delete_failed", key=key, error=str(exc))


async def delete_melody_idea(
    s: AsyncSession, p: Principal, storage: ObjectStorage, song_id: uuid.UUID, idea_id: uuid.UUID
) -> None:
    await _song(s, p, song_id)
    idea = await s.scalar(
        select(MelodyIdea).where(
            MelodyIdea.id == idea_id,
            MelodyIdea.song_id == song_id,
            MelodyIdea.workspace_id == p.workspace_id,
        )
    )
    if idea is None:
        raise NotFound("idea")
    if users := await _users_of(s, idea.asset_id, except_row=idea.id):
        raise Conflict(f"this recording is still used by {', '.join(users)}")
    assets = [idea.preview_asset_id, idea.asset_id]
    await s.delete(idea)
    await s.flush()  # the row goes first; then the files' rows
    keys = await _delete_assets(s, storage, assets)
    await s.commit()
    await _remove_files(storage, keys)


async def delete_voice_take(
    s: AsyncSession, p: Principal, storage: ObjectStorage, song_id: uuid.UUID, take_id: uuid.UUID
) -> None:
    await _song(s, p, song_id)
    take = await s.scalar(
        select(VoiceTake).where(
            VoiceTake.id == take_id,
            VoiceTake.song_id == song_id,
            VoiceTake.workspace_id == p.workspace_id,
        )
    )
    if take is None:
        raise NotFound("take")
    if users := await _users_of(s, take.asset_id, except_row=take.id):
        raise Conflict(f"this take is still used by {', '.join(users)}")
    asset_id = take.asset_id
    await s.delete(take)
    await s.flush()
    keys = await _delete_assets(s, storage, [asset_id])
    await s.commit()
    await _remove_files(storage, keys)
