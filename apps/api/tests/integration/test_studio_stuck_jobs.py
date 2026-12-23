"""Studio jobs the worker never finished (D-140): a crash, or arq's job timeout (whose
CancelledError skips `run_job`'s own failure handling), used to leave a `studio_jobs` row
`running` forever, because the stale-run sweeper only looked at song runs. The sweeper now fails
such a job with a plain reason, exactly once, and a new job still runs."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, update

from omu.db.models import StudioJob
from omu.db.session import get_sessionmaker
from omu.providers.registry import Providers
from omu.services.studio import JOB_TASK
from omu.worker import sweeper
from tests.integration.conftest import RecordingQueue
from tests.integration.test_ideas import song
from tests.integration.test_studio import open_studio, run_tasks

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]
# Database time, like the column the sweeper compares (D-044): never Python's clock.
LONG_AGO = func.now() - timedelta(hours=2)
EXPORT = {"kind": "export", "params": {"format": "wav"}}


async def _job(client: AsyncClient, auth: Auth, project_id: str) -> uuid.UUID:
    r = await client.post(f"/v1/studio/{project_id}/jobs", json=EXPORT, headers=auth("user_u"))
    assert r.status_code == 202, r.text
    return uuid.UUID(r.json()["id"])


async def _set(job_id: uuid.UUID, **values: Any) -> None:
    async with get_sessionmaker()() as s, s.begin():
        await s.execute(update(StudioJob).where(StudioJob.id == job_id).values(**values))


async def _sweep(job_exists: bool = False) -> list[uuid.UUID]:
    async def exists(_job_id: str) -> bool:
        return job_exists

    return await sweeper.sweep_stale_studio_jobs(
        get_sessionmaker(),
        job_exists=exists,
        running_timeout=timedelta(minutes=35),
        queued_grace=timedelta(minutes=10),
    )


async def _status(client: AsyncClient, auth: Auth, job_id: uuid.UUID) -> Any:
    r = await client.get(f"/v1/studio/jobs/{job_id}", headers=auth("user_u"))
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_studio_job_left_running_by_a_crash_is_failed_and_new_jobs_still_run(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue, providers: Providers
) -> None:
    p = await open_studio(client, auth, await song(client, auth, run_job))
    stuck = await _job(client, auth, p["id"])
    queue.tasks.clear()  # the worker took it, set it running, and died: it never finishes
    await _set(stuck, status="running", updated_at=LONG_AGO)

    assert await _sweep() == [stuck]
    job = await _status(client, auth, stuck)
    assert job["status"] == "failed"
    assert "stopped responding" in job["error"] and "run it again" in job["error"]
    assert await _sweep() == []  # failed once, not again

    fresh = await _job(client, auth, p["id"])  # nothing is blocked by the old row
    assert await run_tasks(queue, providers) == ["done"]
    assert (await _status(client, auth, fresh))["status"] == "done"


async def test_healthy_studio_jobs_are_left_alone(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue
) -> None:
    p = await open_studio(client, auth, await song(client, auth, run_job))
    recent = await _job(client, auth, p["id"])
    await _set(recent, status="running")  # running now, within its time
    waiting = await _job(client, auth, p["id"])
    await _set(waiting, created_at=LONG_AGO)  # a long queue whose job is still in Redis
    queue.tasks.clear()

    assert await _sweep(job_exists=True) == []
    assert (await _status(client, auth, recent))["status"] == "running"
    assert (await _status(client, auth, waiting))["status"] == "queued"


def test_the_sweeper_asks_redis_for_the_studio_jobs_real_name() -> None:
    # The sweeper keeps its own copy so the worker's cron doesn't import the Studio (D-061).
    assert sweeper.STUDIO_TASK == JOB_TASK


async def test_a_queued_studio_job_missing_from_the_queue_is_failed(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue
) -> None:
    p = await open_studio(client, auth, await song(client, auth, run_job))
    lost = await _job(client, auth, p["id"])
    await _set(lost, created_at=LONG_AGO)
    queue.tasks.clear()  # Redis lost it before any worker picked it up

    assert await _sweep(job_exists=False) == [lost]
    job = await _status(client, auth, lost)
    assert job["status"] == "failed" and "never started" in job["error"]
