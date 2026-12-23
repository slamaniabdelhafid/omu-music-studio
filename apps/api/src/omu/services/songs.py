"""Song + generation use cases. Every query here is scoped by the caller's workspace."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from omu.auth.principal import Principal
from omu.billing import credits
from omu.billing.plans import generation_cost
from omu.db.models import (
    Asset,
    Candidate,
    Generation,
    Project,
    Song,
    SongMessage,
    SongVersion,
    StageOutput,
    VoiceProfile,
)
from omu.db.models.enums import (
    STAGE_ORDER,
    AssetKind,
    AssetStatus,
    GenerationKind,
    JobStatus,
    MessageRole,
    SongStatus,
    Stage,
    StageStatus,
    VoiceProfileStatus,
)
from omu.pipeline.regeneration import ENTRY_POINTS, plan_regeneration
from omu.pipeline.schemas import (
    Blueprint,
    CreativeBrief,
    GenerationInput,
    GenerationOutput,
    MasterOutput,
    MixOutput,
    RegenerationPlan,
    SelectionOutput,
)
from omu.providers.llm import LLMProvider
from omu.services.llm_usage import record_llm_calls

ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class InvalidInput(Exception):
    pass


async def _require_assets(
    s: AsyncSession, workspace_id: uuid.UUID, ids: list[uuid.UUID], kind: AssetKind
) -> None:
    if not ids:
        return
    found = set(
        await s.scalars(
            select(Asset.id).where(
                Asset.id.in_(ids),
                Asset.workspace_id == workspace_id,
                Asset.kind == kind,
                Asset.status == AssetStatus.READY,
            )
        )
    )
    missing = [str(i) for i in ids if i not in found]
    if missing:
        raise InvalidInput(f"unknown {kind.value} asset(s): {missing}")


async def validate_input(s: AsyncSession, workspace_id: uuid.UUID, inp: GenerationInput) -> None:
    """Every id in user input must exist, be ready, and belong to this workspace."""
    await _require_assets(s, workspace_id, inp.reference_asset_ids, AssetKind.REFERENCE_UPLOAD)
    if inp.sample_asset_id:
        await _require_assets(s, workspace_id, [inp.sample_asset_id], AssetKind.SAMPLE_UPLOAD)
    if inp.voice_profile_id:
        ok = await s.scalar(
            select(VoiceProfile.id).where(
                VoiceProfile.id == inp.voice_profile_id,
                VoiceProfile.workspace_id == workspace_id,
                VoiceProfile.status == VoiceProfileStatus.READY,
            )
        )
        if ok is None:
            raise InvalidInput("voice profile not found or not ready")


async def get_song(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> Song:
    song = await s.scalar(
        select(Song)
        .where(Song.id == song_id, Song.workspace_id == p.workspace_id)
        .options(selectinload(Song.messages), selectinload(Song.versions))
    )
    if song is None:
        raise NotFound("song")
    return song


@dataclass
class VersionStory:
    """Everything behind one version: its run, the takes it chose from, and each stage's plan.
    A regeneration that re-enters late inherits earlier stages (copied into its own stage
    outputs) and chooses among the takes recorded by an earlier run, so takes are found via
    the selected candidate rather than the version's own generation."""

    version: SongVersion
    generation: Generation
    takes: list[Candidate]
    brief: CreativeBrief | None
    blueprint: Blueprint | None
    selection: SelectionOutput | None
    mix: MixOutput | None
    master: MasterOutput | None


async def version_story(
    s: AsyncSession, p: Principal, song_id: uuid.UUID, version_id: uuid.UUID
) -> VersionStory:
    row = (
        await s.execute(
            select(SongVersion, Generation)
            .join(Song, Song.id == SongVersion.song_id)
            .join(Generation, Generation.id == SongVersion.generation_id)
            .where(
                SongVersion.id == version_id,
                SongVersion.song_id == song_id,
                Song.workspace_id == p.workspace_id,
            )
        )
    ).first()
    if row is None:
        raise NotFound("version")
    version, gen = row
    outputs = await _stage_outputs(s, gen.id, list(STAGE_ORDER))

    def parsed[M: BaseModel](stage: Stage, model: type[M]) -> M | None:
        raw = outputs.get(stage)
        return model.model_validate(raw) if raw else None

    takes_from = None
    if version.selected_candidate_id is not None:
        takes_from = await s.scalar(
            select(Candidate.generation_id).where(Candidate.id == version.selected_candidate_id)
        )
    if takes_from is None and (generated := parsed(Stage.GENERATION, GenerationOutput)):
        ids = [c.candidate_id for c in generated.candidates]
        takes_from = await s.scalar(select(Candidate.generation_id).where(Candidate.id.in_(ids)))
    takes = (
        list(
            (
                await s.execute(
                    select(Candidate)
                    .where(Candidate.generation_id == takes_from)
                    .order_by(Candidate.index)
                )
            ).scalars()
        )
        if takes_from
        else []
    )
    return VersionStory(
        version=version,
        generation=gen,
        takes=takes,
        brief=parsed(Stage.DIRECTION, CreativeBrief),
        blueprint=parsed(Stage.BLUEPRINT, Blueprint),
        selection=parsed(Stage.SELECTION, SelectionOutput),
        mix=parsed(Stage.MIXING, MixOutput),
        master=parsed(Stage.MASTERING, MasterOutput),
    )


async def version_runs(
    s: AsyncSession, version_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[GenerationKind, Stage]]:
    """How each version was made (create vs regenerate, and where its run entered)."""
    if not version_ids:
        return {}
    rows = await s.execute(
        select(SongVersion.id, Generation.kind, Generation.entry_stage)
        .join(Generation, Generation.id == SongVersion.generation_id)
        .where(SongVersion.id.in_(version_ids))
    )
    return {vid: (kind, entry) for vid, kind, entry in rows.all()}


async def latest_generation_id(s: AsyncSession, song_id: uuid.UUID) -> uuid.UUID | None:
    return await s.scalar(
        select(Generation.id)
        .where(Generation.song_id == song_id)
        .order_by(Generation.created_at.desc())
        .limit(1)
    )


async def list_songs(s: AsyncSession, p: Principal, limit: int = 50) -> list[Song]:
    rows = await s.scalars(
        select(Song)
        .where(Song.workspace_id == p.workspace_id)
        .order_by(Song.updated_at.desc())
        .limit(limit)
    )
    return list(rows)


@dataclass
class LibraryRow:
    """A song plus what the library list shows at a glance."""

    song: Song
    version_count: int = 0
    current_version_number: int | None = None
    duration_s: float | None = None
    master_asset_id: uuid.UUID | None = None
    latest_run: Generation | None = None
    stages: list[tuple[Stage, StageStatus]] = field(default_factory=list)


async def library_rows(s: AsyncSession, p: Principal, limit: int = 50) -> list[LibraryRow]:
    """Songs with version count, current master, and their latest run's stage states, in a
    fixed number of queries (no per-song round trips)."""
    songs = await list_songs(s, p, limit)
    rows = {song.id: LibraryRow(song) for song in songs}
    if not rows:
        return []
    ids = list(rows)

    for song_id, count in (
        await s.execute(
            select(SongVersion.song_id, func.count())
            .where(SongVersion.song_id.in_(ids))
            .group_by(SongVersion.song_id)
        )
    ).all():
        rows[song_id].version_count = count

    current_ids = [song.current_version_id for song in songs if song.current_version_id]
    if current_ids:
        for song_id, number, master_id, duration in (
            await s.execute(
                select(
                    SongVersion.song_id,
                    SongVersion.version_number,
                    SongVersion.master_asset_id,
                    Asset.duration_s,
                )
                .outerjoin(
                    Asset,
                    (Asset.id == SongVersion.master_asset_id)
                    & (Asset.workspace_id == p.workspace_id),
                )
                .where(SongVersion.id.in_(current_ids))
            )
        ).all():
            row = rows[song_id]
            row.current_version_number, row.master_asset_id, row.duration_s = (
                number,
                master_id,
                duration,
            )

    latest = (
        await s.scalars(
            select(Generation)
            .where(Generation.song_id.in_(ids))
            .ext(distinct_on(Generation.song_id))
            .order_by(Generation.song_id, Generation.created_at.desc())
        )
    ).all()
    by_gen = {g.id: g for g in latest}
    for g in latest:
        rows[g.song_id].latest_run = g
    if by_gen:
        for gen_id, stage, status in (
            await s.execute(
                select(StageOutput.generation_id, StageOutput.stage, StageOutput.status).where(
                    StageOutput.generation_id.in_(list(by_gen))
                )
            )
        ).all():
            rows[by_gen[gen_id].song_id].stages.append((stage, status))
    return [rows[song.id] for song in songs]


async def retry_failed(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> Generation:
    """Resume the song's failed run from the first stage that didn't finish, reusing the
    stages that did. Charges for the work actually re-run (generation_cost of the entry)."""
    song = await s.scalar(
        select(Song)
        .where(Song.id == song_id, Song.workspace_id == p.workspace_id)
        .with_for_update()
    )
    if song is None:
        raise NotFound("song")
    if await s.scalar(
        select(Generation.id).where(Generation.song_id == song.id, Generation.status.in_(ACTIVE))
    ):
        raise Conflict("this song already has a generation in progress")
    failed = await s.scalar(
        select(Generation)
        .where(Generation.song_id == song.id)
        .order_by(Generation.created_at.desc())
        .limit(1)
    )
    if failed is None or failed.status is not JobStatus.FAILED:
        raise Conflict("nothing to retry: the latest run didn't fail")

    statuses = dict(
        (
            await s.execute(
                select(StageOutput.stage, StageOutput.status).where(
                    StageOutput.generation_id == failed.id
                )
            )
        ).all()
    )
    done = {StageStatus.SUCCEEDED, StageStatus.SKIPPED, StageStatus.INHERITED}
    remaining = STAGE_ORDER[STAGE_ORDER.index(failed.entry_stage) :]
    entry = next((st for st in remaining if statuses.get(st) not in done), failed.entry_stage)
    # Re-entering where the failed run itself entered repeats its original inheritance;
    # entering later inherits the stages the failed run did finish.
    parent = failed.parent_generation_id if entry == failed.entry_stage else failed.id

    gen = _new_generation(
        p, song.id, GenerationInput.model_validate(failed.input), failed.kind, entry, parent
    )
    s.add(gen)
    await s.flush()
    s.add(
        SongMessage(
            song_id=song.id,
            role=MessageRole.ASSISTANT,
            content=f"Trying again from where it stopped ({STAGE_ROLE[entry]}).",
            generation_id=gen.id,
        )
    )
    song.status = SongStatus.GENERATING
    await _reserve(s, p, gen)
    await s.commit()
    return gen


# The crew member who owns each stage, in the musician's words (mirrors the web app).
STAGE_ROLE = {
    Stage.DIRECTION: "director",
    Stage.REFERENCE_ANALYSIS: "director",
    Stage.SAMPLE_ANALYSIS: "director",
    Stage.BLUEPRINT: "arranger",
    Stage.GENERATION: "session crew",
    Stage.CRITIC: "critic",
    Stage.SELECTION: "critic",
    Stage.MIXING: "mixer",
    Stage.MASTERING: "mastering engineer",
}


async def get_generation(s: AsyncSession, p: Principal, generation_id: uuid.UUID) -> Generation:
    gen = await s.scalar(
        select(Generation)
        .where(Generation.id == generation_id, Generation.workspace_id == p.workspace_id)
        .options(selectinload(Generation.stage_outputs), selectinload(Generation.candidates))
    )
    if gen is None:
        raise NotFound("generation")
    return gen


async def create_song(
    s: AsyncSession,
    p: Principal,
    *,
    inp: GenerationInput,
    title: str | None,
    project_id: uuid.UUID | None,
) -> tuple[Song, Generation]:
    if project_id is not None:
        owned = await s.scalar(
            select(Project.id).where(
                Project.id == project_id, Project.workspace_id == p.workspace_id
            )
        )
        if owned is None:
            raise NotFound("project")
    await validate_input(s, p.workspace_id, inp)

    song = Song(
        id=uuid.uuid4(),
        workspace_id=p.workspace_id,
        project_id=project_id,
        title=(title or inp.prompt[:80]).strip(),
        status=SongStatus.GENERATING,
    )
    s.add(song)
    await s.flush()  # FK-only link (no relationship()): song must be inserted before its run
    gen = _new_generation(p, song.id, inp, GenerationKind.CREATE, Stage.DIRECTION, None)
    s.add(gen)
    await s.flush()
    s.add(
        SongMessage(
            song_id=song.id, role=MessageRole.USER, content=inp.prompt, generation_id=gen.id
        )
    )
    await _reserve(s, p, gen)
    await s.commit()
    return song, gen


async def _revisable(
    s: AsyncSession, p: Principal, song_id: uuid.UUID, *, lock: bool
) -> tuple[Song, Generation]:
    """The song (workspace-scoped) and the run behind its current version; raises if the song
    can't be revised right now."""
    q = select(Song).where(Song.id == song_id, Song.workspace_id == p.workspace_id)
    song = await s.scalar(q.with_for_update() if lock else q)
    if song is None:
        raise NotFound("song")
    active = await s.scalar(
        select(Generation.id).where(Generation.song_id == song.id, Generation.status.in_(ACTIVE))
    )
    if active is not None:
        raise Conflict("this song already has a generation in progress")
    if song.current_version_id is None:
        raise Conflict("song has no finished version to revise yet")
    parent = await s.scalar(
        select(Generation)
        .join(SongVersion, SongVersion.generation_id == Generation.id)
        .where(SongVersion.id == song.current_version_id)
    )
    assert parent is not None
    return song, parent


async def _require_take_audio(
    s: AsyncSession, p: Principal, parent: Generation, index: int
) -> None:
    """Refuse a take switch to a take whose audio the owner removed (storage cleanup, D-053),
    before a run is started for it."""
    output = await s.scalar(
        select(StageOutput.output).where(
            StageOutput.generation_id == parent.id, StageOutput.stage == Stage.GENERATION
        )
    )
    takes = {c["index"]: c.get("audio_asset_id") for c in (output or {}).get("candidates", [])}
    if index not in takes:
        raise InvalidInput(f"take {index + 1} does not exist")
    ready = await s.scalar(
        select(Asset.id).where(
            Asset.id == uuid.UUID(str(takes[index])),
            Asset.workspace_id == p.workspace_id,
            Asset.status == AssetStatus.READY,
        )
    )
    if ready is None:
        raise InvalidInput(f"take {index + 1}'s audio was removed in a storage cleanup")


async def _route(
    s: AsyncSession, p: Principal, parent: Generation, instruction: str, llm: LLMProvider
) -> RegenerationPlan:
    outputs = await _stage_outputs(s, parent.id, [Stage.DIRECTION, Stage.BLUEPRINT])
    started = time.monotonic()
    plan, usage = await plan_regeneration(
        llm,
        instruction=instruction,
        brief=CreativeBrief.model_validate(outputs[Stage.DIRECTION]),
        blueprint=Blueprint.model_validate(outputs[Stage.BLUEPRINT]),
    )
    # Not a pipeline stage, so its cost goes on llm_calls; it still counts toward spend (D-083).
    record_llm_calls(
        s,
        workspace_id=p.workspace_id,
        song_id=parent.song_id,
        task="regeneration_router",
        usages=[usage],
        duration_ms=round((time.monotonic() - started) * 1000),
    )
    return plan


async def quote_regeneration(
    s: AsyncSession, p: Principal, song_id: uuid.UUID, *, instruction: str, llm: LLMProvider
) -> tuple[RegenerationPlan, int]:
    """No-charge preview: where this instruction would re-enter the pipeline and what it
    would cost. The client confirms by sending the same entry_stage back (D-029)."""
    _song, parent = await _revisable(s, p, song_id, lock=False)
    plan = await _route(s, p, parent, instruction, llm)
    await s.commit()  # keeps the router's cost record (D-083); nothing else changed
    return plan, _cost(p, plan.entry_stage)


async def request_regeneration(
    s: AsyncSession,
    p: Principal,
    song_id: uuid.UUID,
    *,
    instruction: str | None,
    preferred_candidate_index: int | None,
    llm: LLMProvider,
    entry_stage: Stage | None = None,
) -> tuple[Generation, RegenerationPlan]:
    """Update the existing song in place: a new Generation with parent = the current version's
    run, entering the pipeline only where needed. `entry_stage` (from a quote) skips the
    router; the price always follows the stage actually run, so it can't be gamed."""
    if not instruction and preferred_candidate_index is None:
        raise InvalidInput("give an instruction or pick a candidate")
    if entry_stage is not None and entry_stage not in ENTRY_POINTS:
        raise InvalidInput(f"cannot re-enter at {entry_stage.value}")

    song, parent = await _revisable(s, p, song_id, lock=True)
    if preferred_candidate_index is not None:
        await _require_take_audio(s, p, parent, preferred_candidate_index)
    if entry_stage is not None:
        plan = RegenerationPlan(
            entry_stage=entry_stage, rationale=f"Re-running from {entry_stage.value} as planned."
        )
    elif instruction:
        plan = await _route(s, p, parent, instruction, llm)
    else:
        assert preferred_candidate_index is not None  # guaranteed by the check above
        plan = RegenerationPlan(
            entry_stage=Stage.SELECTION,
            rationale=f"Switching to take {preferred_candidate_index + 1}.",
        )

    inp = GenerationInput.model_validate(parent.input).model_copy(
        update={"instruction": instruction, "preferred_candidate_index": preferred_candidate_index}
    )
    gen = _new_generation(p, song.id, inp, GenerationKind.REGENERATE, plan.entry_stage, parent.id)
    s.add(gen)
    await s.flush()
    if instruction:
        s.add(
            SongMessage(
                song_id=song.id, role=MessageRole.USER, content=instruction, generation_id=gen.id
            )
        )
    s.add(
        SongMessage(
            song_id=song.id,
            role=MessageRole.ASSISTANT,
            # Where it re-enters is on the generation (entry_stage); the UI names the crew role.
            content=plan.rationale,
            generation_id=gen.id,
        )
    )
    song.status = SongStatus.GENERATING
    await _reserve(s, p, gen)
    await s.commit()
    return gen, plan


def _cost(p: Principal, entry: Stage) -> int:
    """What a run entering at `entry` costs this principal: nothing in personal mode (D-040)."""
    return generation_cost(entry) if p.charges_credits else 0


async def _reserve(s: AsyncSession, p: Principal, gen: Generation) -> None:
    """Debit the run's credits in the caller's transaction. A free run writes no ledger row
    and can't be refused, so personal mode never blocks or returns 402."""
    if gen.credits_reserved > 0:
        await credits.reserve_for_generation(s, p.workspace_id, gen.id, gen.credits_reserved)


def _new_generation(
    p: Principal,
    song_id: uuid.UUID,
    inp: GenerationInput,
    kind: GenerationKind,
    entry: Stage,
    parent_id: uuid.UUID | None,
) -> Generation:
    return Generation(
        id=uuid.uuid4(),
        workspace_id=p.workspace_id,
        song_id=song_id,
        created_by_user_id=p.user_id,
        kind=kind,
        parent_generation_id=parent_id,
        entry_stage=entry,
        input=inp.model_dump(mode="json"),
        status=JobStatus.QUEUED,
        credits_reserved=_cost(p, entry),
    )


async def _stage_outputs(
    s: AsyncSession, generation_id: uuid.UUID, stages: list[Stage]
) -> dict[Stage, dict[str, Any]]:
    rows = await s.execute(
        select(StageOutput.stage, StageOutput.output).where(
            StageOutput.generation_id == generation_id, StageOutput.stage.in_(stages)
        )
    )
    return {stage: output for stage, output in rows.all()}


async def next_version_number(s: AsyncSession, song_id: uuid.UUID) -> int:
    current = await s.scalar(
        select(func.max(SongVersion.version_number)).where(SongVersion.song_id == song_id)
    )
    return (current or 0) + 1
