"""Stale-run sweeper (DECISIONS D-019 / D-021).

A generation can get stuck when the worker process dies mid-run, when arq's job timeout
cancels it (CancelledError bypasses the job's own failure handling), or when the job is lost
from Redis before any worker picks it up. The sweeper fails such runs through the same guarded
path as the job itself, so the user is refunded exactly once and told what happened.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from arq.jobs import Job
from arq.jobs import JobStatus as ArqJobStatus
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from omu.db.models import Generation, StudioJob
from omu.db.models.enums import JobStatus
from omu.observability import get_logger
from omu.worker.jobs import REFUND_CLAUSE, fail_generation

log = get_logger("omu.sweeper")

JobExists = Callable[[str], Awaitable[bool]]

STALE_MESSAGE = (
    f"This generation stopped responding and was cancelled{REFUND_CLAUSE}. You can try again."
)
# services.studio.JOB_TASK, copied so this cron needn't import the Studio (D-061); a test pins it.
# Its arq job id is f"{STUDIO_TASK}:{job id}" (worker/queue.py).
STUDIO_TASK = "studio_job"
STUDIO_STALE_RUNNING = (
    "The worker stopped responding during this job, so it was marked failed. "
    "Nothing was changed; you can run it again."
)
STUDIO_STALE_QUEUED = (
    "This job never started (it was lost from the worker's queue), so it was marked failed. "
    "Nothing was changed; you can run it again."
)


async def sweep_stale_generations(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    job_exists: JobExists,
    running_timeout: timedelta,
    queued_grace: timedelta,
) -> list[uuid.UUID]:
    """Fail generations that are `running` past the job timeout, or `queued` past a grace
    period with no corresponding job left in the queue. Returns the ids it failed.

    Cutoffs are computed in SQL from the database clock: created_at, started_at and
    finished_at are all written by the database, so no other machine's clock is mixed in
    (D-044)."""
    now = func.now()
    async with sessionmaker() as s:
        running = list(
            await s.scalars(
                select(Generation.id).where(
                    Generation.status == JobStatus.RUNNING,
                    Generation.started_at < now - running_timeout,
                )
            )
        )
        queued = (
            await s.execute(
                select(Generation.id, Generation.queue_job_id).where(
                    Generation.status == JobStatus.QUEUED,
                    Generation.created_at < now - queued_grace,
                )
            )
        ).all()

    failed: list[uuid.UUID] = []
    for gen_id in running:
        if await fail_generation(
            sessionmaker,
            gen_id,
            error_code="stale_running",
            message=f"still running after {running_timeout}",
            user_message=STALE_MESSAGE,
        ):
            failed.append(gen_id)
    for gen_id, job_id in queued:
        # A long queue is not a failure: only sweep if the job is genuinely gone.
        if job_id and await job_exists(job_id):
            continue
        if await fail_generation(
            sessionmaker,
            gen_id,
            error_code="stale_queued",
            message="queued job missing from the queue",
            user_message=STALE_MESSAGE,
        ):
            failed.append(gen_id)
    if failed:
        log.warning(
            "sweeper.failed_stale_generations",
            count=len(failed),
            generation_ids=[str(i) for i in failed],
        )
    return failed


async def sweep_stale_studio_jobs(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    job_exists: JobExists,
    running_timeout: timedelta,
    queued_grace: timedelta,
) -> list[uuid.UUID]:
    """Fail Studio jobs `running` past the job timeout, or `queued` past a grace period with no
    job left in the queue. Same cutoffs and database clock as for generations. `run_job` sets
    `running` with a commit, so `updated_at` is when it started. Each update re-checks the
    status, so a job that finished meanwhile is never overwritten."""
    now = func.now()
    async with sessionmaker() as s:
        running = list(
            await s.scalars(
                select(StudioJob.id).where(
                    StudioJob.status == "running", StudioJob.updated_at < now - running_timeout
                )
            )
        )
        queued = list(
            await s.scalars(
                select(StudioJob.id).where(
                    StudioJob.status == "queued", StudioJob.created_at < now - queued_grace
                )
            )
        )
    lost = [i for i in queued if not await job_exists(f"{STUDIO_TASK}:{i}")]

    failed: list[uuid.UUID] = []
    for status, ids, reason in (
        ("running", running, STUDIO_STALE_RUNNING),
        ("queued", lost, STUDIO_STALE_QUEUED),
    ):
        if not ids:
            continue
        async with sessionmaker() as s, s.begin():
            done = await s.scalars(
                update(StudioJob)
                .where(StudioJob.id.in_(ids), StudioJob.status == status)
                .values(status="failed", error=reason)
                .returning(StudioJob.id)
            )
            failed.extend(done)
    if failed:
        log.warning(
            "sweeper.failed_stale_studio_jobs",
            count=len(failed),
            job_ids=[str(i) for i in failed],
        )
    return failed


async def sweep(ctx: dict[str, Any]) -> int:
    """arq cron entry point."""
    redis = ctx["redis"]

    async def job_exists(job_id: str) -> bool:
        status = await Job(job_id, redis).status()
        return status is not ArqJobStatus.not_found

    settings = ctx["settings"]
    running_timeout = timedelta(seconds=settings.generation_job_timeout_s + 300)
    queued_grace = timedelta(minutes=10)
    failed = await sweep_stale_generations(
        ctx["sessionmaker"],
        job_exists=job_exists,
        running_timeout=running_timeout,
        queued_grace=queued_grace,
    )
    studio = await sweep_stale_studio_jobs(
        ctx["sessionmaker"],
        job_exists=job_exists,
        running_timeout=running_timeout,
        queued_grace=queued_grace,
    )
    return len(failed) + len(studio)


async def expire_billing_grace(ctx: dict[str, Any]) -> int:
    """arq cron: drop workspaces to Free when a past_due grace period has run out (D-028)."""
    from omu.billing.service import expire_grace_periods

    changed = await expire_grace_periods(
        ctx["sessionmaker"], grace=timedelta(days=ctx["settings"].billing_grace_days)
    )
    if changed:
        log.info("billing.grace_expired", workspace_ids=[str(w) for w in changed])
    return len(changed)
