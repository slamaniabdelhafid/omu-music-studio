"""How the API hands work to the worker."""

from __future__ import annotations

import uuid
from typing import Protocol

from arq.connections import ArqRedis


class JobQueue(Protocol):
    async def enqueue_generation(self, generation_id: uuid.UUID) -> str: ...

    async def enqueue_task(self, name: str, item_id: uuid.UUID) -> str:
        """A short audio task for the worker (melody tracking, a voice take's check, D-093):
        the worker, not the API, loads the audio libraries (D-061)."""
        ...


class ArqJobQueue:
    def __init__(self, pool: ArqRedis) -> None:
        self._pool = pool

    async def enqueue_generation(self, generation_id: uuid.UUID) -> str:
        job_id = f"generation:{generation_id}"  # arq de-duplicates on job id
        await self._pool.enqueue_job("run_generation", str(generation_id), _job_id=job_id)
        return job_id

    async def enqueue_task(self, name: str, item_id: uuid.UUID) -> str:
        job_id = f"{name}:{item_id}"
        await self._pool.enqueue_job(name, str(item_id), _job_id=job_id)
        return job_id
