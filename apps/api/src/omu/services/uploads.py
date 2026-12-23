"""User audio uploads: references, samples, voice clips.

Flow: `start_upload` creates a pending Asset and a signed direct-upload target → the browser
uploads straight to storage → `complete_upload` checks the stored object (size limit, real
audio by magic bytes, sha256) and marks it ready. Anything that fails verification is deleted.
Nothing user-supplied ever becomes part of a storage key.
"""

from __future__ import annotations

import asyncio
import hashlib
import unicodedata
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.audio_codec import probe
from omu.audio_formats import ACCEPTED_TYPES, sniff_audio
from omu.auth.principal import Principal
from omu.db.models import Asset, VoiceProfile
from omu.db.models.enums import AssetKind, AssetStatus
from omu.pipeline.db_store import storage_key
from omu.providers.storage import ObjectStorage, UploadTarget
from omu.services.songs import Conflict, InvalidInput, NotFound

MB = 1024 * 1024
UPLOAD_KINDS: dict[AssetKind, int] = {  # kind -> max bytes
    AssetKind.REFERENCE_UPLOAD: 50 * MB,
    AssetKind.SAMPLE_UPLOAD: 25 * MB,
    AssetKind.VOICE_CLIP: 25 * MB,
    AssetKind.HUM_UPLOAD: 15 * MB,  # a short idea (D-093)
    AssetKind.VOICE_TAKE: 50 * MB,  # a full-length vocal (D-094)
}
MAX_PENDING_UPLOADS = 20


def clean_filename(name: str) -> str:
    """Display-only filename: basename, no control characters, bounded length."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(
        c for c in unicodedata.normalize("NFC", base) if unicodedata.category(c)[0] != "C"
    )
    return base.strip()[:255] or "upload"


@dataclass(frozen=True)
class StartedUpload:
    asset: Asset
    target: UploadTarget


async def start_upload(
    s: AsyncSession,
    p: Principal,
    storage: ObjectStorage,
    *,
    kind: AssetKind,
    filename: str,
    content_type: str,
    size_bytes: int,
) -> StartedUpload:
    if kind not in UPLOAD_KINDS:
        raise InvalidInput(f"{kind.value} is not an uploadable kind")
    canonical = ACCEPTED_TYPES.get(content_type.lower().split(";")[0].strip())
    if canonical is None:
        raise InvalidInput(f"unsupported content type {content_type!r}")
    limit = UPLOAD_KINDS[kind]
    if not 0 < size_bytes <= limit:
        raise InvalidInput(f"file must be between 1 byte and {limit // MB} MB")
    pending = await s.scalar(
        select(func.count()).where(
            Asset.workspace_id == p.workspace_id, Asset.status == AssetStatus.PENDING_UPLOAD
        )
    )
    if (pending or 0) >= MAX_PENDING_UPLOADS:
        raise InvalidInput("too many unfinished uploads; complete or delete some first")

    asset_id = uuid.uuid4()
    asset = Asset(
        id=asset_id,
        workspace_id=p.workspace_id,
        kind=kind,
        status=AssetStatus.PENDING_UPLOAD,
        storage_key=storage_key(p.workspace_id, kind, asset_id, canonical),
        content_type=canonical,
        size_bytes=size_bytes,
        original_filename=clean_filename(filename),
        meta={"max_bytes": limit},
    )
    s.add(asset)
    await s.commit()
    target = storage.signed_upload(asset.storage_key, canonical, limit)
    return StartedUpload(asset, target)


async def _owned_upload(s: AsyncSession, p: Principal, asset_id: uuid.UUID) -> Asset:
    asset = await s.scalar(
        select(Asset)
        .where(
            Asset.id == asset_id,
            Asset.workspace_id == p.workspace_id,
            Asset.kind.in_(list(UPLOAD_KINDS)),
            Asset.status != AssetStatus.DELETED,
        )
        .with_for_update()
    )
    if asset is None:
        raise NotFound("upload")
    return asset


async def complete_upload(
    s: AsyncSession, p: Principal, storage: ObjectStorage, asset_id: uuid.UUID
) -> Asset:
    asset = await _owned_upload(s, p, asset_id)
    if asset.status is AssetStatus.READY:
        return asset  # idempotent
    size = await storage.size(asset.storage_key)
    if size is None:
        raise InvalidInput("no file has been uploaded for this asset yet")

    problem = None
    data = b""
    if size > UPLOAD_KINDS[asset.kind]:
        problem = "file is larger than the limit for this kind of upload"
    else:
        data = await storage.get(asset.storage_key)
        sniffed = sniff_audio(data[:16])
        if sniffed is None:
            problem = "file is not a supported audio format"
    if problem is not None:
        await storage.delete(asset.storage_key)
        asset.status = AssetStatus.DELETED
        asset.meta = {**asset.meta, "rejected": problem}
        await s.commit()
        raise InvalidInput(problem)

    asset.status = AssetStatus.READY
    asset.content_type = sniffed or asset.content_type
    asset.size_bytes = size
    asset.sha256 = hashlib.sha256(data).hexdigest()
    # Duration for anything libsndfile reads (WAV, FLAC, MP3, OGG); None for M4A/AAC/WebM.
    info = await asyncio.to_thread(probe, data)
    asset.duration_s = info.duration_s if info else None
    await s.commit()
    return asset


async def list_uploads(
    s: AsyncSession, p: Principal, kind: AssetKind | None = None, limit: int = 100
) -> list[Asset]:
    q = select(Asset).where(
        Asset.workspace_id == p.workspace_id,
        Asset.status == AssetStatus.READY,
        Asset.kind.in_([kind] if kind else list(UPLOAD_KINDS)),
    )
    return list(await s.scalars(q.order_by(Asset.created_at.desc()).limit(limit)))


async def delete_upload(
    s: AsyncSession, p: Principal, storage: ObjectStorage, asset_id: uuid.UUID
) -> None:
    asset = await _owned_upload(s, p, asset_id)
    used_by = await s.scalar(
        select(VoiceProfile.name).where(
            VoiceProfile.workspace_id == p.workspace_id, VoiceProfile.target_asset_id == asset.id
        )
    )
    if used_by is not None:
        # The profile would stay "ready" without its clip, and the next song in that voice fail.
        raise Conflict(
            f'this clip is the voice of the voice profile "{used_by}"; '
            "keep it while that profile exists"
        )
    await storage.delete(asset.storage_key)
    asset.status = AssetStatus.DELETED
    await s.commit()
