"""Short audio tasks the API hands to the worker (D-093, D-094): pitch tracking for a hum idea,
the check of a voice take. The audio libraries load here, never in the API (D-061)."""

from __future__ import annotations

import uuid
from typing import Any

from omu.services import ideas


async def analyze_melody(ctx: dict[str, Any], idea_id: str) -> str:
    async with ctx["sessionmaker"]() as s:
        return await ideas.analyze_melody(s, ctx["providers"].storage, uuid.UUID(idea_id))


async def check_voice_take(ctx: dict[str, Any], take_id: str) -> str:
    async with ctx["sessionmaker"]() as s:
        return await ideas.check_voice_take(s, ctx["providers"].storage, uuid.UUID(take_id))


async def studio_job(ctx: dict[str, Any], job_id: str) -> str:
    """A Studio export, separation or processing job (D-118)."""
    from omu.studio.jobs import run_job

    async with ctx["sessionmaker"]() as s:
        return await run_job(s, ctx["providers"], uuid.UUID(job_id))
