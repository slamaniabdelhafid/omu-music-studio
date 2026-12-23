"""Worker jobs. `run_generation` executes one Generation row end to end.

Lifecycle: queued -> running -> succeeded | failed. On success the song gets a new
SongVersion (same song id — regeneration never forks). On failure the reserved credits are
refunded (idempotently) and the song keeps its previous version if it had one.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from omu.billing import credits
from omu.db.models import Generation, Song, SongMessage, SongVersion, StageOutput
from omu.db.models.enums import (
    STAGE_ORDER,
    GenerationKind,
    JobStatus,
    MessageRole,
    SongStatus,
    Stage,
    StageStatus,
)
from omu.observability import get_logger
from omu.pipeline.db_store import DbPipelineStore
from omu.pipeline.graph import run_pipeline
from omu.pipeline.nodes._common import StageFailed
from omu.pipeline.schemas import (
    STAGE_OUTPUT_SCHEMAS,
    GenerationInput,
    RegenerationPlan,
    SelectionOutput,
    SelectionReason,
)
from omu.pipeline.state import PipelineContext, PipelineState
from omu.providers.gpu import GpuJobFailed, GpuUnavailable
from omu.providers.llm import LLMError
from omu.providers.registry import Providers
from omu.services.songs import next_version_number

log = get_logger("omu.worker")


async def _inherited_outputs(
    s: AsyncSession, parent_id: uuid.UUID, entry: Stage
) -> tuple[dict[Stage, Any], int | None]:
    before = STAGE_ORDER[: STAGE_ORDER.index(entry)]
    rows = (
        await s.execute(
            select(StageOutput).where(
                StageOutput.generation_id == parent_id, StageOutput.stage.in_(before)
            )
        )
    ).scalars()
    inherited: dict[Stage, Any] = {}
    previous_selected: int | None = None
    for row in rows:
        if row.status is StageStatus.SKIPPED or not row.output:
            inherited[row.stage] = None
        else:
            inherited[row.stage] = STAGE_OUTPUT_SCHEMAS[row.stage].model_validate(row.output)
    selection = await s.scalar(
        select(StageOutput.output).where(
            StageOutput.generation_id == parent_id, StageOutput.stage == Stage.SELECTION
        )
    )
    if selection:
        previous_selected = SelectionOutput.model_validate(selection).selected_index
    return inherited, previous_selected


async def execute_generation(
    generation_id: uuid.UUID,
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    providers: Providers,
    candidates_per_generation: int,
    critic_pass_mark: float | None = None,
    use_reference_audio: bool = False,
) -> JobStatus:
    async with sessionmaker() as s, s.begin():
        gen = await s.get(Generation, generation_id, with_for_update=True)
        if gen is None or gen.status is not JobStatus.QUEUED:
            log.warning(
                "generation.skip",
                generation_id=str(generation_id),
                status=getattr(gen, "status", None),
            )
            return gen.status if gen else JobStatus.FAILED
        gen.status = JobStatus.RUNNING
        # Lifecycle times come from the database clock, like created_at, so the sweeper can
        # compare them in SQL without mixing in this machine's clock (D-044).
        gen.started_at = func.now()
        workspace_id, song_id = gen.workspace_id, gen.song_id
        entry, parent_id, kind = gen.entry_stage, gen.parent_generation_id, gen.kind
        inp = GenerationInput.model_validate(gen.input)
        inherited, previous_selected = (
            await _inherited_outputs(s, parent_id, entry) if parent_id else ({}, None)
        )

    bound = log.bind(generation_id=str(generation_id), workspace_id=str(workspace_id))
    store = DbPipelineStore(
        sessionmaker,
        providers.storage,
        generation_id=generation_id,
        workspace_id=workspace_id,
        parent_generation_id=parent_id,
    )
    ctx = PipelineContext(
        providers,
        store,
        candidates_per_generation,
        critic_pass_mark=critic_pass_mark,
        use_reference_audio=use_reference_audio,
    )
    regen = (
        RegenerationPlan(entry_stage=entry, rationale="")
        if kind is GenerationKind.REGENERATE
        else None
    )
    try:
        final = await run_pipeline(
            ctx,
            inp,
            entry_stage=entry,
            inherited=inherited,
            regeneration=regen,
            previous_selected_index=previous_selected,
        )
    except Exception as exc:
        stage = exc.stage.value if isinstance(exc, StageFailed) else None
        bound.exception("generation.failed", stage=stage)
        hint = failure_hint(exc)
        await fail_generation(
            sessionmaker,
            generation_id,
            error_code=f"stage_failed:{stage}" if stage else type(exc).__name__,
            message=str(exc),
            **({"user_message": f"This version failed{REFUND_CLAUSE}. {hint}"} if hint else {}),
        )
        return JobStatus.FAILED

    if not await _succeed(sessionmaker, generation_id, song_id, final):
        bound.warning("generation.result_discarded", reason="no longer running (swept?)")
        return JobStatus.FAILED
    await _remember_taste(providers, workspace_id, final)
    bound.info("generation.succeeded")
    return JobStatus.SUCCEEDED


async def _succeed(
    sm: async_sessionmaker[AsyncSession],
    generation_id: uuid.UUID,
    song_id: uuid.UUID,
    final: PipelineState,
) -> bool:
    """Publish the run as the song's new version. Returns False (and changes nothing) if the
    generation is no longer running — e.g. the sweeper already failed and refunded it."""
    selected = final["selection"].selected_index
    candidate = next(c for c in final["generation"].candidates if c.index == selected)
    async with sm() as s, s.begin():
        song = await s.get(Song, song_id, with_for_update=True)
        gen = await s.get(Generation, generation_id, with_for_update=True)
        assert song is not None and gen is not None
        if gen.status is not JobStatus.RUNNING:
            return False
        version = SongVersion(
            id=uuid.uuid4(),
            song_id=song_id,
            version_number=await next_version_number(s, song_id),
            generation_id=generation_id,
            selected_candidate_id=candidate.candidate_id,
            mix_asset_id=final["mixing"].mix_asset_id,
            master_asset_id=final["mastering"].master_asset_id,
        )
        s.add(version)
        await s.flush()
        song.current_version_id = version.id
        song.status = SongStatus.READY
        gen.status = JobStatus.SUCCEEDED
        gen.current_stage = None
        gen.finished_at = func.now()
        s.add(
            SongMessage(
                song_id=song_id,
                role=MessageRole.ASSISTANT,
                content=_ready_message(
                    version.version_number,
                    final["selection"],
                    len(final["generation"].candidates),
                ),
                generation_id=generation_id,
            )
        )
    return True


def _ready_message(number: int, selection: SelectionOutput, takes: int) -> str:
    """The crew's note on a finished version, in the musician's words (takes count from 1)."""
    take = selection.selected_index + 1
    why = {
        SelectionReason.TOP_SCORE: f"The critic picked take {take} of {takes}.",
        SelectionReason.USER_CHOICE: f"Using take {take}, as you asked.",
        SelectionReason.NEXT_BEST: f"Swapped to take {take}, the critic's next favourite.",
    }[selection.reason]
    # Genre, tempo and key are in the version's plan; the note says only what's new.
    return f"Version {number} is ready. {why}"


REFUND_CLAUSE = "; your credits were refunded"


def failure_hint(exc: BaseException) -> str | None:
    """What the user can do about a failure we recognise (from the exception and its causes), in
    one sentence; None for the rest. Never the raw exception text: it can hold paths and URLs."""
    seen: BaseException | None = exc
    for _ in range(10):
        if seen is None:
            break
        if isinstance(seen, GpuUnavailable):
            return (
                "The GPU isn't reachable: start a GPU session (or wait until it says Ready), "
                "then ask for the version again."
            )
        if isinstance(seen, GpuJobFailed) and "API key" in str(seen):
            return "The GPU service refused the server's key (ACE_STEP_API_KEY): fix it first."
        if isinstance(seen, LLMError):  # its own causes (an HTTP timeout) aren't the GPU's
            if "API key" in str(seen):
                return "The LLM provider refused the server's API key: fix it first."
            return None
        if isinstance(seen, TimeoutError):
            return "A GPU job ran too long and was stopped. Try again, or a shorter song."
        seen = seen.__cause__ or seen.__context__
    return None


async def fail_generation(
    sm: async_sessionmaker[AsyncSession],
    generation_id: uuid.UUID,
    *,
    error_code: str,
    message: str,
    user_message: str = f"Something went wrong generating this version{REFUND_CLAUSE}.",
) -> bool:
    """Fail a queued/running generation: refund, restore the song's status, tell the user.
    No-op (returns False) if it already finished — safe to call from the job and the sweeper.
    A run that cost nothing (personal mode) gets the message without REFUND_CLAUSE."""
    async with sm() as s, s.begin():
        gen = await s.get(Generation, generation_id, with_for_update=True)
        if gen is None or gen.status not in (JobStatus.QUEUED, JobStatus.RUNNING):
            return False
        song = await s.get(Song, gen.song_id, with_for_update=True)
        assert song is not None
        gen.status = JobStatus.FAILED
        gen.finished_at = func.now()
        gen.error_code = error_code[:64]
        gen.error_message = message[:2000]
        song.status = SongStatus.READY if song.current_version_id else SongStatus.FAILED
        await credits.refund_generation(s, gen.workspace_id, gen.id, gen.credits_reserved)
        s.add(
            SongMessage(
                song_id=song.id,
                role=MessageRole.ASSISTANT,
                content=(
                    user_message
                    if gen.credits_reserved > 0
                    else user_message.replace(REFUND_CLAUSE, "")
                ),
                generation_id=gen.id,
            )
        )
    return True


async def _remember_taste(
    providers: Providers, workspace_id: uuid.UUID, final: PipelineState
) -> None:
    """Feed the completed brief into the workspace's style memory (best effort)."""
    brief = final["direction"]
    moods = ", ".join(brief.mood_descriptors)
    summary = f"{brief.genre}; {moods}; {brief.tempo_min}-{brief.tempo_max} bpm"
    try:
        [vector] = await providers.embedder.embed([summary])
        await providers.memory.upsert(
            workspace_id, uuid.uuid4(), vector, {"type": "brief", "summary": summary}
        )
    except Exception:
        log.exception("taste_memory.upsert_failed", workspace_id=str(workspace_id))


async def run_generation(ctx: dict[str, Any], generation_id: str) -> str:
    """arq entry point."""
    status = await execute_generation(
        uuid.UUID(generation_id),
        sessionmaker=ctx["sessionmaker"],
        providers=ctx["providers"],
        candidates_per_generation=ctx["settings"].candidates_per_generation,
        critic_pass_mark=ctx["settings"].critic_pass_mark,
        use_reference_audio=ctx["settings"].acestep_use_reference_audio,
    )
    return status.value
