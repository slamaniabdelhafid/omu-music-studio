"""Stale-run sweeper: stuck runs are failed and refunded exactly once; healthy ones untouched."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, update

from omu.db.models import Generation
from omu.db.models.enums import JobStatus
from omu.db.session import get_sessionmaker
from omu.providers.music import GeneratedAudio, MockMusicGenerator, MusicRequest
from omu.providers.registry import Providers
from omu.worker.sweeper import sweep_stale_generations

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]
BODY = {"input": {"prompt": "sweeper test song"}}
# Times are database time, like the columns the sweeper compares (D-044): never Python's clock.
LONG_AGO = func.now() - timedelta(hours=2)


async def _submit(client: AsyncClient, auth: Auth) -> tuple[str, uuid.UUID]:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_s"))
    assert r.status_code == 202, r.text
    return r.json()["song_id"], uuid.UUID(r.json()["generation"]["id"])


async def _set(gen_id: uuid.UUID, **values: Any) -> None:
    async with get_sessionmaker()() as s, s.begin():
        await s.execute(update(Generation).where(Generation.id == gen_id).values(**values))


async def _sweep(job_exists: bool = False, **kw: Any) -> list[uuid.UUID]:
    async def exists(_job_id: str) -> bool:
        return job_exists

    return await sweep_stale_generations(
        get_sessionmaker(),
        job_exists=exists,
        running_timeout=kw.get("running_timeout", timedelta(minutes=35)),
        queued_grace=kw.get("queued_grace", timedelta(minutes=10)),
    )


async def _credits(client: AsyncClient, auth: Auth) -> int:
    return int((await client.get("/v1/me", headers=auth("user_s"))).json()["credits"])


async def test_stuck_running_generation_is_failed_and_refunded_once(
    client: AsyncClient, auth: Auth, charged: bool
) -> None:
    c = 1 if charged else 0  # personal mode: nothing charged, nothing refunded
    song_id, gen_id = await _submit(client, auth)
    await _set(gen_id, status=JobStatus.RUNNING, started_at=LONG_AGO)
    assert await _credits(client, auth) == 10 * c

    assert await _sweep() == [gen_id]
    assert await _sweep() == []  # second pass is a no-op

    detail = (await client.get(f"/v1/generations/{gen_id}", headers=auth("user_s"))).json()
    assert detail["status"] == "failed" and detail["error_code"] == "stale_running"
    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_s"))).json()
    assert song["status"] == "failed"
    note = song["messages"][-1]["content"]
    assert "stopped responding" in note and ("credits were refunded" in note) == charged
    assert await _credits(client, auth) == 15 * c


async def test_recent_running_generation_is_left_alone(client: AsyncClient, auth: Auth) -> None:
    _, gen_id = await _submit(client, auth)
    await _set(gen_id, status=JobStatus.RUNNING, started_at=func.now())
    assert await _sweep() == []


async def test_old_queued_generation_swept_only_if_job_is_gone(
    client: AsyncClient, auth: Auth
) -> None:
    _, gen_id = await _submit(client, auth)
    await _set(gen_id, created_at=LONG_AGO)
    assert await _sweep(job_exists=True) == []  # long queue, job still there: keep waiting
    assert await _sweep(job_exists=False) == [gen_id]
    detail = (await client.get(f"/v1/generations/{gen_id}", headers=auth("user_s"))).json()
    assert detail["error_code"] == "stale_queued"


async def test_recent_queued_generation_is_left_alone(client: AsyncClient, auth: Auth) -> None:
    await _submit(client, auth)
    assert await _sweep(job_exists=False) == []


async def test_run_finishing_after_being_swept_is_discarded(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers, charged: bool
) -> None:
    """A slow run that completes after the sweeper refunded it must not publish a version."""
    song_id, gen_id = await _submit(client, auth)
    original = MockMusicGenerator(max_seconds=0.25)
    swept: list[uuid.UUID] = []

    async def slow_generate(request: MusicRequest) -> GeneratedAudio:
        if not swept:
            swept.extend(await _sweep(running_timeout=timedelta(seconds=-1)))
        return await original.generate(request)

    providers.music.generate = slow_generate  # type: ignore[method-assign]
    assert (await run_job(gen_id)).value == "failed"
    assert swept == [gen_id]

    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_s"))).json()
    assert song["versions"] == [] and song["current_version_id"] is None
    assert await _credits(client, auth) == (15 if charged else 0)
