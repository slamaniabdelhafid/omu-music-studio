"""Songs, regeneration, and generation status."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.api.deps import JobQueueDep, PrincipalDep, ProvidersDep, SessionDep
from omu.api.schemas import (
    BriefOut,
    CandidateOut,
    CreateSongIn,
    GenerationDetailOut,
    GenerationOut,
    MasterNotesOut,
    MixNotesOut,
    RegenerateIn,
    RegenerationQuoteIn,
    RegenerationQuoteOut,
    RunSummaryOut,
    SectionOut,
    SongOut,
    SongPlanOut,
    SongSummaryOut,
    StageOut,
    StageStateOut,
    StemOut,
    SubmittedOut,
    VersionDetailOut,
    VoiceNotesOut,
)
from omu.auth.principal import Principal
from omu.billing.credits import InsufficientCredits
from omu.db.models import Asset, Generation
from omu.db.session import get_sessionmaker
from omu.observability import get_logger
from omu.providers.storage import ObjectStorage
from omu.services import songs as svc
from omu.services.storage import playback_keys
from omu.worker.jobs import REFUND_CLAUSE, fail_generation
from omu.worker.queue import JobQueue

router = APIRouter(prefix="/v1", tags=["songs"])
log = get_logger(__name__)


def _http(exc: Exception) -> HTTPException:
    match exc:
        case svc.NotFound():
            return HTTPException(status.HTTP_404_NOT_FOUND, f"{exc} not found")
        case svc.Conflict():
            return HTTPException(status.HTTP_409_CONFLICT, str(exc))
        case svc.InvalidInput():
            return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
        case InsufficientCredits():
            return HTTPException(
                status.HTTP_402_PAYMENT_REQUIRED,
                {"error": "insufficient_credits", "needed": exc.needed, "balance": exc.balance},
            )
    raise exc


async def _signed_urls(
    s: AsyncSession, p: Principal, storage: ObjectStorage, ids: list[uuid.UUID | None]
) -> dict[uuid.UUID, str]:
    """Signed player URLs: the MP3 preview where there is one; removed audio gets none."""
    keys = await playback_keys(s, p.workspace_id, ids)
    return {aid: storage.signed_download_url(key) for aid, key in keys.items()}


async def _enqueue(s: AsyncSession, queue: JobQueue, gen: Generation) -> None:
    """Hand off to the worker. If Redis is down, fail the run and refund immediately rather
    than leaving it queued forever."""
    try:
        gen.queue_job_id = await queue.enqueue_generation(gen.id)
        await s.commit()
    except Exception as exc:
        log.exception("generation.enqueue_failed", generation_id=str(gen.id))
        await s.rollback()
        await fail_generation(
            get_sessionmaker(),
            gen.id,
            error_code="enqueue_failed",
            message=f"{type(exc).__name__}: {exc}",
            user_message=f"We couldn't start this generation{REFUND_CLAUSE}.",
        )
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "queue unavailable") from exc


@router.post("/songs", status_code=status.HTTP_202_ACCEPTED)
async def create_song(
    body: CreateSongIn, s: SessionDep, p: PrincipalDep, queue: JobQueueDep
) -> SubmittedOut:
    try:
        song, gen = await svc.create_song(
            s, p, inp=body.input, title=body.title, project_id=body.project_id
        )
    except (svc.NotFound, svc.InvalidInput, InsufficientCredits) as exc:
        raise _http(exc) from exc
    await _enqueue(s, queue, gen)
    return SubmittedOut(song_id=song.id, generation=GenerationOut.model_validate(gen))


@router.get("/songs")
async def list_songs(
    s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> list[SongSummaryOut]:
    out = []
    rows = await svc.library_rows(s, p)
    masters = await _signed_urls(s, p, providers.storage, [r.master_asset_id for r in rows])
    for row in rows:
        item = SongSummaryOut.model_validate(row.song)
        item.version_count = row.version_count
        item.current_version_number = row.current_version_number
        item.duration_s = row.duration_s
        item.master_url = masters.get(row.master_asset_id) if row.master_asset_id else None
        if row.latest_run is not None:
            item.latest_run = RunSummaryOut(
                id=row.latest_run.id,
                status=row.latest_run.status,
                current_stage=row.latest_run.current_stage,
                stages=[StageStateOut(stage=st, status=ss) for st, ss in row.stages],
            )
        out.append(item)
    return out


@router.post("/songs/{song_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_song(
    song_id: uuid.UUID, s: SessionDep, p: PrincipalDep, queue: JobQueueDep
) -> SubmittedOut:
    """Resume a failed run from where it stopped; charges only for the work re-run."""
    try:
        gen = await svc.retry_failed(s, p, song_id)
    except (svc.NotFound, svc.Conflict, InsufficientCredits) as exc:
        raise _http(exc) from exc
    await _enqueue(s, queue, gen)
    return SubmittedOut(song_id=song_id, generation=GenerationOut.model_validate(gen))


@router.get("/songs/{song_id}")
async def get_song(
    song_id: uuid.UUID, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> SongOut:
    try:
        song = await svc.get_song(s, p, song_id)
    except svc.NotFound as exc:
        raise _http(exc) from exc
    urls = await _signed_urls(
        s,
        p,
        providers.storage,
        [v.mix_asset_id for v in song.versions] + [v.master_asset_id for v in song.versions],
    )
    out = SongOut.model_validate(song)
    out.latest_generation_id = await svc.latest_generation_id(s, song.id)
    master_ids = [v.master_asset_id for v in song.versions if v.master_asset_id]
    durations = (
        dict(
            (
                await s.execute(
                    select(Asset.id, Asset.duration_s).where(
                        Asset.id.in_(master_ids), Asset.workspace_id == p.workspace_id
                    )
                )
            ).all()
        )
        if master_ids
        else {}
    )
    runs = await svc.version_runs(s, [v.id for v in song.versions])
    for v_out, v in zip(out.versions, song.versions, strict=True):
        v_out.kind, v_out.entry_stage = runs.get(v.id, (None, None))
        v_out.mix_url = urls.get(v.mix_asset_id) if v.mix_asset_id else None
        v_out.master_url = urls.get(v.master_asset_id) if v.master_asset_id else None
        v_out.duration_s = durations.get(v.master_asset_id) if v.master_asset_id else None
    return out


@router.get("/songs/{song_id}/versions/{version_id}")
async def get_version(
    song_id: uuid.UUID,
    version_id: uuid.UUID,
    s: SessionDep,
    p: PrincipalDep,
    providers: ProvidersDep,
) -> VersionDetailOut:
    try:
        story = await svc.version_story(s, p, song_id, version_id)
    except svc.NotFound as exc:
        raise _http(exc) from exc
    urls = await _signed_urls(s, p, providers.storage, [c.audio_asset_id for c in story.takes])
    takes = []
    for c in story.takes:
        take = CandidateOut.model_validate(c)
        take.audio_url = urls.get(c.audio_asset_id) if c.audio_asset_id else None
        take.audio_removed = c.audio_asset_id is not None and take.audio_url is None
        takes.append(take)
    sel, bp, mix, master = story.selection, story.blueprint, story.mix, story.master
    return VersionDetailOut(
        id=story.version.id,
        version_number=story.version.version_number,
        kind=story.generation.kind,
        entry_stage=story.generation.entry_stage,
        created_at=story.version.created_at,
        takes=takes,
        selected_index=sel.selected_index if sel else None,
        selection_reason=sel.reason if sel else None,
        ranking=sel.ranking if sel else [],
        brief=BriefOut(
            genre=story.brief.genre,
            moods=story.brief.mood_descriptors,
            vocal_style=story.brief.vocal_style,
        )
        if story.brief
        else None,
        plan=SongPlanOut(
            bpm=bp.bpm,
            key=bp.key,
            time_signature=bp.time_signature,
            sections=[
                SectionOut(name=x.name, kind=x.kind, duration_s=x.duration_s, energy=x.energy)
                for x in bp.sections
            ],
            notes=bp.arrangement_notes,
        )
        if bp
        else None,
        mix=MixNotesOut(
            notes=mix.plan.bus_notes,
            stems=[StemOut(stem=x.stem, gain_db=x.gain_db, pan=x.pan) for x in mix.plan.stems],
        )
        if mix
        else None,
        master=MasterNotesOut(
            target_lufs=master.plan.target_lufs,
            measured_lufs=master.measured_lufs,
            notes=master.plan.notes,
        )
        if master
        else None,
        voice=VoiceNotesOut(
            converter=mix.voice.converter,
            separator=mix.voice.separator,
            disclosure=mix.voice.disclosure,
        )
        if mix and mix.voice
        else None,
        voice_failed=mix.voice_failed if mix else None,
    )


@router.post("/songs/{song_id}/regenerate", status_code=status.HTTP_202_ACCEPTED)
async def regenerate(
    song_id: uuid.UUID,
    body: RegenerateIn,
    s: SessionDep,
    p: PrincipalDep,
    providers: ProvidersDep,
    queue: JobQueueDep,
) -> SubmittedOut:
    try:
        gen, plan = await svc.request_regeneration(
            s,
            p,
            song_id,
            instruction=body.instruction,
            preferred_candidate_index=body.preferred_candidate_index,
            llm=providers.llm,
            entry_stage=body.entry_stage,
        )
    except (svc.NotFound, svc.Conflict, svc.InvalidInput, InsufficientCredits) as exc:
        raise _http(exc) from exc
    await _enqueue(s, queue, gen)
    return SubmittedOut(
        song_id=song_id, generation=GenerationOut.model_validate(gen), note=plan.rationale
    )


@router.post("/songs/{song_id}/regenerate/plan")
async def plan_regeneration(
    song_id: uuid.UUID,
    body: RegenerationQuoteIn,
    s: SessionDep,
    p: PrincipalDep,
    providers: ProvidersDep,
) -> RegenerationQuoteOut:
    """Preview where a revision re-enters the pipeline and its credit cost. Charges nothing."""
    try:
        plan, cost = await svc.quote_regeneration(
            s, p, song_id, instruction=body.instruction, llm=providers.llm
        )
    except (svc.NotFound, svc.Conflict) as exc:
        raise _http(exc) from exc
    return RegenerationQuoteOut(
        entry_stage=plan.entry_stage, rationale=plan.rationale, credits=cost
    )


@router.get("/generations/{generation_id}")
async def get_generation(
    generation_id: uuid.UUID, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> GenerationDetailOut:
    try:
        gen = await svc.get_generation(s, p, generation_id)
    except svc.NotFound as exc:
        raise _http(exc) from exc
    urls = await _signed_urls(s, p, providers.storage, [c.audio_asset_id for c in gen.candidates])
    candidates = []
    for c in gen.candidates:
        out = CandidateOut.model_validate(c)
        out.audio_url = urls.get(c.audio_asset_id) if c.audio_asset_id else None
        out.audio_removed = c.audio_asset_id is not None and out.audio_url is None
        candidates.append(out)
    return GenerationDetailOut(
        **GenerationOut.model_validate(gen).model_dump(),
        stages=[StageOut.model_validate(x) for x in gen.stage_outputs],
        candidates=candidates,
    )
