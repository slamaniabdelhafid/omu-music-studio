"""Recording LLM calls that belong to no pipeline run (D-083), so they count toward spend."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from omu.db.models import LlmCall
from omu.providers.llm import LLMUsage


def record_llm_calls(
    s: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    song_id: uuid.UUID | None,
    task: str,
    usages: Iterable[LLMUsage],
    duration_ms: int | None = None,
) -> list[LlmCall]:
    """One row per call, added to the caller's transaction (the caller commits). The wall time,
    when given, is for the whole task and goes on its first row."""
    rows = []
    for i, u in enumerate(usages):
        row = LlmCall(
            workspace_id=workspace_id,
            song_id=song_id,
            task=task,
            provider=u.provider,
            model=u.model,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cost_usd=None if u.cost_usd is None else Decimal(str(u.cost_usd)),
            duration_ms=duration_ms if i == 0 else None,
        )
        s.add(row)
        rows.append(row)
    return rows
