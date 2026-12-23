"""Studio jobs, run by the worker (D-118): export, separate, process.

Each job reads the SAVED project at run time, writes new assets (never changes an existing one)
and puts their ids in `result`. A failure is stored on the row with its reason; the job never
stays `running`.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import uuid
from typing import Any

import numpy as np
import soundfile as sf
from sqlalchemy.ext.asyncio import AsyncSession

from omu.audio_codec import probe
from omu.db.models import Asset, SongVersion, StudioJob, StudioProject
from omu.db.models.enums import AssetKind, AssetStatus
from omu.observability import get_logger
from omu.pipeline.db_store import storage_key
from omu.providers.dsp import Audio, decode
from omu.providers.registry import Providers
from omu.providers.storage import LocalFileStorage
from omu.services import spool
from omu.studio import render
from omu.studio.model import ProjectDoc

log = get_logger(__name__)
WAV = "audio/wav"
MP3 = "audio/mpeg"


def encode(x: np.ndarray, rate: int, fmt: str) -> tuple[bytes, str]:
    buf = io.BytesIO()
    if fmt == "mp3":
        # libsndfile's LAME encoder (no ffmpeg): about 160-190 kbit/s at this setting (D-053).
        sf.write(
            buf,
            np.clip(x, -1, 1),
            rate,
            format="MP3",
            subtype="MPEG_LAYER_III",
            bitrate_mode="CONSTANT",
            compression_level=0.45,
        )
        return buf.getvalue(), MP3
    sf.write(buf, x, rate, format="WAV", subtype="PCM_24")
    return buf.getvalue(), WAV


async def save_asset(
    s: AsyncSession,
    providers: Providers,
    *,
    workspace_id: uuid.UUID,
    kind: AssetKind,
    data: bytes,
    content_type: str,
    meta: dict[str, Any],
    stem_name: str | None = None,
    source_asset_id: uuid.UUID | None = None,
) -> Asset:
    asset_id = uuid.uuid4()
    key = storage_key(workspace_id, kind, asset_id, content_type)
    await providers.storage.put(key, data, content_type)
    digest = hashlib.sha256(data).hexdigest()
    if isinstance(providers.storage, LocalFileStorage):
        # A GPU download now stored (stems, a trained voice model): its spool copy goes, but only
        # if the stored file re-hashed from disk is the same (D-060 item 15, as db_store does).
        await asyncio.to_thread(spool.release_if_stored, providers.storage.path_of(key), digest)
    info = probe(data)
    asset = Asset(
        id=asset_id,
        workspace_id=workspace_id,
        kind=kind,
        status=AssetStatus.READY,
        storage_key=key,
        content_type=content_type,
        size_bytes=len(data),
        sha256=digest,
        duration_s=info.duration_s if info else None,
        stem_name=stem_name,
        source_asset_id=source_asset_id,
        meta=meta,
    )
    s.add(asset)
    await s.flush()
    return asset


async def load_decoded(
    s: AsyncSession, providers: Providers, ids: set[uuid.UUID], workspace_id: uuid.UUID
) -> dict[uuid.UUID, Audio]:
    out: dict[uuid.UUID, Audio] = {}
    for asset_id in ids:
        asset = await s.get(Asset, asset_id)
        if asset is None or asset.workspace_id != workspace_id:
            raise ValueError(f"audio {asset_id} is missing")
        data = await providers.storage.get(asset.storage_key)
        out[asset_id] = await asyncio.to_thread(decode, data)
    return out


async def run_export(
    s: AsyncSession, providers: Providers, job: StudioJob, project: StudioProject
) -> dict[str, Any]:
    doc = ProjectDoc.model_validate(project.data)
    fmt = str(job.params.get("format", "wav"))
    decoded = await load_decoded(s, providers, doc.asset_ids(), project.workspace_id)
    sources = await asyncio.to_thread(render.load_sources, doc, decoded)
    mix = await asyncio.to_thread(render.render_mix, doc, sources)
    data, ctype = await asyncio.to_thread(encode, mix, doc.sample_rate, fmt)
    meta = {"origin": "studio_export", "project_id": str(project.id), "what": "mix", "format": fmt}
    asset = await save_asset(
        s,
        providers,
        workspace_id=project.workspace_id,
        kind=AssetKind.STUDIO_EXPORT,
        data=data,
        content_type=ctype,
        meta={**meta, "label": f"Full mix ({fmt.upper()})"},
    )
    result: dict[str, Any] = {"mix_asset_id": str(asset.id), "format": fmt}
    if job.params.get("stems"):
        frames = render.frames_for(doc)
        tracks: dict[str, str] = {}
        for track in doc.tracks:
            if not track.clips:
                continue
            x = await asyncio.to_thread(
                render.render_track, track, sources, doc.sample_rate, frames
            )
            x = render.trim_tail(x, doc)
            tdata, tctype = await asyncio.to_thread(encode, x, doc.sample_rate, "wav")
            t_asset = await save_asset(
                s,
                providers,
                workspace_id=project.workspace_id,
                kind=AssetKind.STUDIO_EXPORT,
                data=tdata,
                content_type=tctype,
                meta={**meta, "what": "track", "track": track.name, "label": track.name},
            )
            tracks[track.id] = str(t_asset.id)
        result["tracks"] = tracks
    return result


async def run_separate(
    s: AsyncSession, providers: Providers, project: StudioProject
) -> dict[str, Any]:
    """Separate the version's master once more (only reachable while a real separator runs: the
    API refuses the job otherwise). New stem assets; the original stays as it is."""
    version = await s.get(SongVersion, project.source_version_id)
    if version is None or version.master_asset_id is None:
        raise ValueError("the song version has no master to separate")
    master = await s.get(Asset, version.master_asset_id)
    assert master is not None
    audio = await providers.storage.get(master.storage_key)
    stems = await providers.separator.separate(audio)
    name = getattr(providers.separator, "NAME", "unknown")
    out: dict[str, str] = {}
    for stem, data in stems.items():
        asset = await save_asset(
            s,
            providers,
            workspace_id=project.workspace_id,
            kind=AssetKind.STEM,
            data=data,
            content_type=WAV,
            stem_name=stem,
            source_asset_id=master.id,
            meta={"separator": name, "origin": "studio_separate"},
        )
        out[stem] = str(asset.id)
    return {"stems": out, "separator": name}


async def run_job(s: AsyncSession, providers: Providers, job_id: uuid.UUID) -> str:
    job = await s.get(StudioJob, job_id)
    if job is None or job.status != "queued":
        return "skipped"
    job.status = "running"
    await s.commit()
    try:
        project = await s.get(StudioProject, job.project_id)
        assert project is not None
        if job.kind == "export":
            job.result = await run_export(s, providers, job, project)
        elif job.kind == "separate":
            job.result = await run_separate(s, providers, project)
        elif job.kind == "process":
            from omu.studio.process import run_process

            job.result = await run_process(s, providers, job, project)
        else:
            raise ValueError(f"unknown job kind {job.kind}")
        job.status = "done"
    except Exception as exc:  # the row says what failed; never left running
        await s.rollback()
        job = await s.get(StudioJob, job_id)
        assert job is not None
        job.status, job.error = "failed", f"{type(exc).__name__}: {exc}"[:500]
        log.warning("studio.job_failed", job_id=str(job_id), error=job.error)
    await s.commit()
    return job.status
