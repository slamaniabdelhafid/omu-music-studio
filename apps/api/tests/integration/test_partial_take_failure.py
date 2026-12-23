"""When one take fails, its sibling takes are stopped before the run is marked failed, so
nothing is written for a failed run afterwards (no late candidates or audio assets)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from omu.db.models import Asset, Candidate, Generation
from omu.db.models.enums import AssetKind, JobStatus
from omu.db.session import get_sessionmaker
from omu.providers.music import GeneratedAudio, MockMusicGenerator, MusicRequest
from omu.providers.registry import Providers
from tests.integration.test_songs_api import BODY

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]


async def _rows(generation_id: uuid.UUID) -> tuple[int, int]:
    async with get_sessionmaker()() as s:
        candidates = await s.scalar(
            select(func.count())
            .select_from(Candidate)
            .where(Candidate.generation_id == generation_id)
        )
        audio = await s.scalar(
            select(func.count()).select_from(Asset).where(Asset.kind == AssetKind.CANDIDATE_AUDIO)
        )
    return int(candidates or 0), int(audio or 0)


async def test_failed_take_stops_its_siblings(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    real = MockMusicGenerator(max_seconds=0.25)
    calls = 0
    finished_after_failure: list[int] = []

    async def first_fails_others_slow(request: MusicRequest) -> GeneratedAudio:
        nonlocal calls
        me, calls = calls, calls + 1
        if me == 0:
            await asyncio.sleep(0.05)
            raise RuntimeError("GPU worker dropped take 1")
        await asyncio.sleep(0.5)  # still generating when take 1 fails
        finished_after_failure.append(me)
        return await real.generate(request)

    providers.music.generate = first_fails_others_slow  # type: ignore[method-assign]
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    gen_id = uuid.UUID(r.json()["generation"]["id"])
    assert (await run_job(gen_id)).value == "failed"

    # Give any still-running sibling ample time to finish and write.
    await asyncio.sleep(1.0)
    assert finished_after_failure == []  # siblings were cancelled, not left running
    assert await _rows(gen_id) == (0, 0)
    async with get_sessionmaker()() as s:
        gen = await s.get(Generation, gen_id)
        assert gen is not None and gen.status is JobStatus.FAILED
