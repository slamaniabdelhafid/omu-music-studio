"""OMU Studio projects (D-118): open a song in the Studio, save the arrangement, store recordings,
queue processing, export and separation jobs.

Workspace-scoped like every song service: another workspace's song, project or asset is "not found".
The API only stores rows and files and enqueues; audio work runs in the worker (D-061).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.audio_codec import probe
from omu.auth.principal import Principal
from omu.db.models import Asset, Generation, Song, SongVersion, StudioJob, StudioProject
from omu.db.models.enums import AssetKind, AssetStatus, Stage
from omu.pipeline.db_store import storage_key
from omu.pipeline.schemas import Blueprint, MixOutput
from omu.providers.storage import LocalFileStorage, ObjectStorage
from omu.services.songs import Conflict, InvalidInput, NotFound, _stage_outputs
from omu.studio.model import SCHEMA_VERSION, Clip, Master, ProjectDoc, Track
from omu.studio.preview import PEAKS_SUFFIX, PREVIEW_SUFFIX
from omu.worker.queue import JobQueue

JOB_TASK = "studio_job"
MAX_RECORDING_BYTES = 300 * 1024 * 1024  # about 25 minutes of 48 kHz mono 24-bit WAV
MAX_DOC_BYTES = 2 * 1024 * 1024
# Audio a project may use: the song's own audio, recordings and the Studio's processed copies.
USABLE_KINDS = frozenset(
    {
        AssetKind.STEM,
        AssetKind.MIX,
        AssetKind.MASTER,
        AssetKind.CANDIDATE_AUDIO,
        AssetKind.VOICE_TAKE,
        AssetKind.STUDIO_PROCESSED,
    }
)
STEM_TRACKS = (  # stem name -> (track name, kind)
    ("vocals", "AI Vocals", "ai_vocal"),
    ("drums", "Drums", "instrumental"),
    ("bass", "Bass", "instrumental"),
    ("other", "Other instruments", "instrumental"),
)
STEM_NOTES = {
    "demucs": "Separated from the song when it was made (Demucs).",
    "mock": "MOCK stem: the whole mix at half volume (development), not a real separation.",
    "unknown": "Stem from the song's mixing stage; which separator made it wasn't recorded.",
}


@dataclass
class AssetView:
    id: uuid.UUID
    url: str
    kind: str
    duration_s: float | None
    stem_name: str | None
    separator: str | None
    label: str
    preview_url: str | None = None
    peaks_url: str | None = None


@dataclass
class ProjectView:
    project: StudioProject
    doc: ProjectDoc
    assets: dict[uuid.UUID, AssetView]
    stems: str  # real | mock | unknown | missing
    stems_note: str
    current_version_id: uuid.UUID | None


async def _song(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> Song:
    song = await s.scalar(
        select(Song).where(Song.id == song_id, Song.workspace_id == p.workspace_id)
    )
    if song is None:
        raise NotFound("song")
    return song


async def _project(s: AsyncSession, p: Principal, project_id: uuid.UUID) -> StudioProject:
    row = await s.scalar(
        select(StudioProject).where(
            StudioProject.id == project_id, StudioProject.workspace_id == p.workspace_id
        )
    )
    if row is None:
        raise NotFound("project")
    return row


def _label(a: Asset) -> str:
    if a.kind == AssetKind.STEM:
        return f"{(a.stem_name or 'stem').capitalize()} stem"
    return {
        AssetKind.MASTER: "Original mix",
        AssetKind.MIX: "Mix",
        AssetKind.CANDIDATE_AUDIO: "Take",
        AssetKind.VOICE_TAKE: "Recording",
        AssetKind.STUDIO_PROCESSED: str(a.meta.get("label") or "Processed"),
    }.get(a.kind, a.kind.value)


async def asset_views(
    s: AsyncSession, p: Principal, storage: ObjectStorage, ids: set[uuid.UUID]
) -> dict[uuid.UUID, AssetView]:
    if not ids:
        return {}
    light = isinstance(storage, LocalFileStorage)  # the files route makes them (D-130)

    def sign(key: str) -> str:
        return storage.signed_download_url(key, expires_s=6 * 3600)

    rows = await s.scalars(
        select(Asset).where(
            Asset.id.in_(ids),
            Asset.workspace_id == p.workspace_id,
            Asset.status == AssetStatus.READY,
        )
    )
    return {
        a.id: AssetView(
            id=a.id,
            url=storage.signed_download_url(a.storage_key, expires_s=6 * 3600),
            kind=a.kind.value,
            duration_s=a.duration_s,
            stem_name=a.stem_name,
            separator=(a.meta or {}).get("separator") if a.kind == AssetKind.STEM else None,
            label=_label(a),
            preview_url=sign(a.storage_key + PREVIEW_SUFFIX) if light else None,
            peaks_url=sign(a.storage_key + PEAKS_SUFFIX) if light else None,
        )
        for a in rows
    }


async def _version_audio(
    s: AsyncSession, version: SongVersion
) -> tuple[Asset | None, dict[str, Asset], Blueprint | None]:
    """The version's master, its stems (if the mixing stage stored them) and its blueprint."""
    master = await s.get(Asset, version.master_asset_id) if version.master_asset_id else None
    gen = await s.get(Generation, version.generation_id)
    stems: dict[str, Asset] = {}
    blueprint = None
    if gen is not None:
        outputs = await _stage_outputs(s, gen.id, [Stage.MIXING, Stage.BLUEPRINT])
        if outputs.get(Stage.BLUEPRINT):
            try:
                blueprint = Blueprint.model_validate(outputs[Stage.BLUEPRINT])
            except ValidationError:
                blueprint = None
        if outputs.get(Stage.MIXING):
            try:
                ids = MixOutput.model_validate(outputs[Stage.MIXING]).stem_asset_ids
            except ValidationError:
                ids = {}
            for name, asset_id in ids.items():
                a = await s.get(Asset, asset_id)
                if a is not None and a.status == AssetStatus.READY:
                    stems[name] = a
    return master, stems, blueprint


def _stems_status(stems: dict[str, Asset]) -> tuple[str, str]:
    if not stems:
        return "missing", (
            "This version has no separated stems, so the Studio shows the whole mix as one track. "
            "Separating needs a GPU session."
        )
    seps = {(a.meta or {}).get("separator") or "unknown" for a in stems.values()}
    if seps == {"demucs"}:
        return "real", STEM_NOTES["demucs"]
    if "mock" in seps:
        return "mock", STEM_NOTES["mock"]
    return "unknown", STEM_NOTES["unknown"]


def _uid() -> str:
    return uuid.uuid4().hex[:12]


def _clip(asset: Asset, name: str, fallback_s: float) -> Clip:
    return Clip(
        id=_uid(),
        asset_id=asset.id,
        name=name,
        start=0.0,
        duration=float(asset.duration_s or fallback_s or 1.0),
    )


def _stem_tracks(stems: dict[str, Asset], fallback: float) -> list[Track]:
    tracks: list[Track] = []
    for stem, name, kind in STEM_TRACKS:
        if stem in stems:
            sep = (stems[stem].meta or {}).get("separator") or "unknown"
            tracks.append(
                Track(
                    id=_uid(),
                    name=name,
                    kind=kind,
                    clips=[_clip(stems[stem], name, fallback)],
                    source_note=STEM_NOTES.get(sep, STEM_NOTES["unknown"]),
                )
            )
    return tracks


def initial_doc(
    title: str,
    master: Asset | None,
    stems: dict[str, Asset],
    blueprint: Blueprint | None,
    *,
    show_mock_stems: bool = False,
) -> ProjectDoc:
    """The tracks a song opens with: its stems when they are real, the original mix (muted when
    stems are there, for comparison) and an empty "My Vocals" track ready for recording.

    Mock stems (copies of the mix, D-129) are left out unless `show_mock_stems` (a development
    flag): then the Original mix is the one track that plays."""
    fallback = blueprint.total_duration_s if blueprint else 0.0
    status = _stems_status(stems)[0]
    hide = status == "mock" and not show_mock_stems and master is not None
    shown: dict[str, Asset] = {} if hide else stems
    tracks = _stem_tracks(shown, fallback)
    if master is not None:
        tracks.append(
            Track(
                id=_uid(),
                name="Original mix",
                kind="mix",
                mute=bool(shown),
                clips=[_clip(master, "Original mix", fallback)],
                source_note="The song as OMU made it (mixed and mastered). Never changed.",
            )
        )
    tracks.append(Track(id=_uid(), name="My Vocals", kind="vocal"))
    bpm = float(blueprint.bpm) if blueprint else None
    sig: tuple[int, int] = (4, 4)
    if blueprint and "/" in blueprint.time_signature:
        top, _, bottom = blueprint.time_signature.partition("/")
        if top.isdigit() and bottom.isdigit() and 1 <= int(top) <= 16 and int(bottom) in (2, 4, 8):
            sig = (int(top), int(bottom))
    return ProjectDoc(
        title=title[:200],
        bpm=bpm,
        time_signature=sig,
        key=blueprint.key if blueprint else None,
        master=Master(),
        tracks=tracks,
        meta={"origin": "song", "stems": status, **({"mock_stems_hidden": True} if hide else {})},
    )


def reconcile_stems(
    doc: ProjectDoc, stems: dict[str, Asset], *, show_mock_stems: bool = False
) -> ProjectDoc | None:
    """Bring a saved project in line with its song's stems (D-129); None when nothing changes.

    - Mock stems, flag off: tracks whose clips all play a mock stem are removed (recordings,
      processed copies and the Original mix stay), and the Original mix is unmuted when no stem
      track is left, so the song plays as itself. Remembered in meta (`mock_stems_hidden`).
    - Real stems after mock ones were hidden: the real stem tracks are added before the Original
      mix, which is muted for comparison, as a fresh project with real stems opens.
    """
    status = _stems_status(stems)[0]
    stem_ids = {a.id for a in stems.values()}
    meta = dict(doc.meta)
    if status == "mock" and not show_mock_stems:
        # Only the separator's own tracks, untouched: an AI vocal or instrumental track whose
        # every clip plays a mock stem with no processed version. A track the owner made, or a
        # stem they processed, stays. And only when the Original mix is there to play instead.
        def mock_only(t: Track) -> bool:
            return (
                t.kind in ("ai_vocal", "instrumental")
                and bool(t.clips)
                and all(c.asset_id in stem_ids and not c.versions for c in t.clips)
            )

        if not any(t.kind == "mix" and t.clips for t in doc.tracks):
            return None
        keep = [t for t in doc.tracks if not mock_only(t)]
        if len(keep) == len(doc.tracks):
            return None
        stems_left = any(t.kind in ("ai_vocal", "instrumental") and t.clips for t in keep)
        keep = [
            t.model_copy(update={"mute": False}) if t.kind == "mix" and not stems_left else t
            for t in keep
        ]
        meta.update(stems="mock", mock_stems_hidden=True)
        return doc.model_copy(update={"tracks": keep, "meta": meta})
    if status == "real" and meta.get("mock_stems_hidden"):
        # Every real stem that no clip plays yet becomes a track (some may already be in use: a
        # processed mock stem track the batch switched over, final review S-3).
        used = {c.asset_id for t in doc.tracks for c in t.clips}
        missing = {k: a for k, a in stems.items() if a.id not in used}
        if not missing:
            return None
        fallback = max((a.duration_s or 0.0 for a in stems.values()), default=0.0)
        new = _stem_tracks(missing, fallback)
        tracks: list[Track] = []
        for t in doc.tracks:
            if t.kind == "mix" and new:
                tracks.extend(new)
                new = []
                t = t.model_copy(update={"mute": True})
            tracks.append(t)
        meta.update(stems="real", mock_stems_hidden=False)
        return doc.model_copy(update={"tracks": new + tracks, "meta": meta})
    return None


async def _view(
    s: AsyncSession,
    p: Principal,
    storage: ObjectStorage,
    row: StudioProject,
    song: Song,
    *,
    show_mock_stems: bool = False,
    reconcile: bool = False,
) -> ProjectView:
    doc = ProjectDoc.model_validate(row.data)
    stems: dict[str, Asset] = {}
    if row.source_version_id:
        version = await s.get(SongVersion, row.source_version_id)
        if version is not None:
            _, stems, _ = await _version_audio(s, version)
    if reconcile and (fixed := reconcile_stems(doc, stems, show_mock_stems=show_mock_stems)):
        doc = fixed
        row.data = doc.model_dump(mode="json")
        row.revision += 1
        await s.commit()
    status, note = _stems_status(stems)
    if status == "mock" and not show_mock_stems:
        note = (
            "This song has no real stems yet, so the Studio plays the Original mix as one "
            "track. Real stems need a GPU session."
        )
    ids = doc.asset_ids() | {a.id for a in stems.values()}
    return ProjectView(
        project=row,
        doc=doc,
        assets=await asset_views(s, p, storage, ids),
        stems=status,
        stems_note=note,
        current_version_id=song.current_version_id,
    )


async def open_project(
    s: AsyncSession,
    p: Principal,
    storage: ObjectStorage,
    song_id: uuid.UUID,
    *,
    show_mock_stems: bool = False,
) -> ProjectView:
    """The song's project, created on first open from its current version."""
    song = await _song(s, p, song_id)
    row = await s.scalar(select(StudioProject).where(StudioProject.song_id == song.id))
    if row is None:
        if song.current_version_id is None:
            raise Conflict("this song has no finished version to open in the Studio yet")
        version = await s.get(SongVersion, song.current_version_id)
        assert version is not None
        master, stems, blueprint = await _version_audio(s, version)
        if master is None and not stems:
            raise Conflict("this version has no audio to open")
        doc = initial_doc(
            song.title or "Untitled", master, stems, blueprint, show_mock_stems=show_mock_stems
        )
        row = StudioProject(
            workspace_id=p.workspace_id,
            song_id=song.id,
            source_version_id=version.id,
            schema_version=SCHEMA_VERSION,
            revision=1,
            data=doc.model_dump(mode="json"),
        )
        s.add(row)
        await s.commit()
    return await _view(s, p, storage, row, song, show_mock_stems=show_mock_stems, reconcile=True)


async def get_project(
    s: AsyncSession,
    p: Principal,
    storage: ObjectStorage,
    project_id: uuid.UUID,
    *,
    show_mock_stems: bool = False,
) -> ProjectView:
    row = await _project(s, p, project_id)
    song = await _song(s, p, row.song_id)
    return await _view(s, p, storage, row, song, show_mock_stems=show_mock_stems)


async def _check_assets(s: AsyncSession, p: Principal, ids: set[uuid.UUID]) -> None:
    if not ids:
        return
    rows = await s.execute(
        select(Asset.id, Asset.kind, Asset.status).where(
            Asset.id.in_(ids), Asset.workspace_id == p.workspace_id
        )
    )
    found = {r.id: r for r in rows}
    for asset_id in ids:
        r = found.get(asset_id)
        if r is None:
            raise InvalidInput(f"audio {asset_id} is not in your library")
        if r.status != AssetStatus.READY or r.kind not in USABLE_KINDS:
            raise InvalidInput(f"audio {asset_id} can't be used in the Studio")


async def save_project(
    s: AsyncSession,
    p: Principal,
    storage: ObjectStorage,
    project_id: uuid.UUID,
    *,
    revision: int,
    data: dict[str, Any],
) -> ProjectView:
    """Replace the document. A save based on an older revision is refused (another tab saved in
    between), so nothing is overwritten silently."""
    row = await s.scalar(
        select(StudioProject)
        .where(StudioProject.id == project_id, StudioProject.workspace_id == p.workspace_id)
        .with_for_update()
    )
    if row is None:
        raise NotFound("project")
    if revision != row.revision:
        raise Conflict(
            f"the project changed since you loaded it (revision {row.revision}, yours {revision}); "
            "reload to get the latest"
        )
    try:
        doc = ProjectDoc.model_validate(data)
    except ValidationError as exc:
        raise InvalidInput(f"the project is not valid: {exc.errors()[0]['msg']}") from exc
    stored = doc.model_dump(mode="json")
    if len(json.dumps(stored)) > MAX_DOC_BYTES:
        raise InvalidInput("the project is too large to save")
    await _check_assets(s, p, doc.asset_ids())
    row.data = stored
    row.revision += 1
    await s.commit()
    song = await _song(s, p, row.song_id)
    return await _view(s, p, storage, row, song)


async def add_recording(
    s: AsyncSession,
    p: Principal,
    storage: ObjectStorage,
    project_id: uuid.UUID,
    data: bytes,
    *,
    take: int | None,
) -> AssetView:
    """Store a take recorded in the Studio, as the owner's voice take (kept on this server; usable
    later for voice enrolment, docs/VOICE-PLAN.md). WAV or FLAC only: the browser records PCM."""
    row = await _project(s, p, project_id)
    if not data:
        raise InvalidInput("the recording is empty")
    if len(data) > MAX_RECORDING_BYTES:
        raise InvalidInput("the recording is too large (over 300 MB)")
    info = probe(data)
    if info is None or info.format not in ("WAV", "FLAC"):
        raise InvalidInput("the recording must be a WAV or FLAC file")
    if info.duration_s < 0.05:
        raise InvalidInput("the recording is too short")
    content_type = "audio/wav" if info.format == "WAV" else "audio/flac"
    asset_id = uuid.uuid4()
    key = storage_key(p.workspace_id, AssetKind.VOICE_TAKE, asset_id, content_type)
    await storage.put(key, data, content_type)
    asset = Asset(
        id=asset_id,
        workspace_id=p.workspace_id,
        kind=AssetKind.VOICE_TAKE,
        status=AssetStatus.READY,
        storage_key=key,
        content_type=content_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        duration_s=info.duration_s,
        meta={
            "origin": "studio",
            "project_id": str(row.id),
            "song_id": str(row.song_id),
            "take": take,
            "sample_rate": info.samplerate,
            "channels": info.channels,
            "owner_voice": True,  # recorded by the owner in the Studio (VOICE-PLAN §2)
        },
    )
    s.add(asset)
    await s.commit()
    views = await asset_views(s, p, storage, {asset.id})
    return views[asset.id]


JOB_KINDS = ("process", "export", "separate")
OPERATIONS = ("clean", "enhance", "ai_mix", "ai_master")


async def create_job(
    s: AsyncSession,
    p: Principal,
    queue: JobQueue,
    project_id: uuid.UUID,
    *,
    kind: str,
    params: dict[str, Any],
    separation_available: bool,
) -> StudioJob:
    row = await _project(s, p, project_id)
    doc = ProjectDoc.model_validate(row.data)
    if kind not in JOB_KINDS:
        raise InvalidInput(f"kind must be one of {', '.join(JOB_KINDS)}")
    if kind == "process":
        if params.get("operation") not in OPERATIONS:
            raise InvalidInput(f"operation must be one of {', '.join(OPERATIONS)}")
        found = doc.find_clip(str(params.get("clip_id", "")))
        if found is None:
            raise InvalidInput("that clip isn't in the saved project; save first")
    elif kind == "export":
        if params.get("format", "wav") not in ("wav", "mp3"):
            raise InvalidInput("format must be wav or mp3")
        if doc.end_s() <= 0:
            raise InvalidInput("the arrangement is empty")
    elif kind == "separate":
        if not separation_available:
            raise Conflict(
                "separating stems needs the GPU: start a GPU session, then click Separate stems "
                "again. OMU never treats the mixed file as stems."
            )
        if row.source_version_id is None:
            raise Conflict("this project has no song version to separate")
    job = StudioJob(
        workspace_id=p.workspace_id,
        project_id=row.id,
        kind=kind,
        status="queued",
        params={**params, "revision": row.revision},
        result={},
    )
    s.add(job)
    await s.commit()
    await queue.enqueue_task(JOB_TASK, job.id)
    return job


async def get_job(s: AsyncSession, p: Principal, job_id: uuid.UUID) -> StudioJob:
    job = await s.scalar(
        select(StudioJob).where(StudioJob.id == job_id, StudioJob.workspace_id == p.workspace_id)
    )
    if job is None:
        raise NotFound("job")
    return job
