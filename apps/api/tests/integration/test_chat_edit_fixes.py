"""The four fixes from the branch review (D-083): router LLM cost recorded and counted toward
spend, a readable error when the LLM fails, and edits that say they stay on their version.
(Automation limits are unit-tested in tests/unit/test_edits.py.)"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import BaseModel
from sqlalchemy import func, select

from omu.db.models import LlmCall, SongMessage
from omu.db.session import get_sessionmaker
from omu.providers.llm import Check, LLMError, LLMResult
from omu.providers.registry import Providers
from omu.services.gpu_spend import spend
from tests.integration.conftest import isolated_settings
from tests.integration.test_chat_edits import master_lasts, say, song

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]
PRICE = 0.00125  # what each priced call costs in these tests


class PricedLLM:
    """The mock LLM's answers, with a price on every call, as DeepSeek's provider records."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def structured[T: BaseModel](
        self, *, system: str, prompt: str, schema: type[T], task: str, check: Check | None = None
    ) -> LLMResult[T]:
        r = await self.inner.structured(
            system=system, prompt=prompt, schema=schema, task=task, check=check
        )
        return replace(r, usage=replace(r.usage, model="priced-mock", cost_usd=PRICE))


class FailingLLM:
    """An LLM provider that answers nothing, like DeepSeek with an empty balance."""

    async def structured(self, **_kw: Any) -> Any:
        raise LLMError("the LLM account has no balance left (402)")


async def calls(task: str | None = None) -> list[LlmCall]:
    async with get_sessionmaker()() as s:
        q = select(LlmCall)
        if task:
            q = q.where(LlmCall.task == task)
        return list(await s.scalars(q))


async def test_router_cost_is_recorded_and_counts_toward_spend(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    await master_lasts(sid, 180)
    async with get_sessionmaker()() as s:
        before = (await spend(s, isolated_settings())).llm
    providers.llm = PricedLLM(providers.llm)

    assert (await say(client, auth, sid, "make it quieter")).status_code == 200
    routed = await calls("edit_router")
    assert len(routed) == 1
    assert routed[0].song_id == uuid.UUID(sid) and float(routed[0].cost_usd or 0) == PRICE
    assert routed[0].input_tokens > 0 and routed[0].duration_ms is not None

    # A creative edit costs two calls: the edit router, then the regeneration planner.
    assert (await say(client, auth, sid, "give it new drums")).status_code == 200
    assert len(await calls("edit_router")) == 3

    # The free quote on the song page is recorded too (it had no record before, D-029).
    r = await client.post(
        f"/v1/songs/{sid}/regenerate/plan",
        json={"instruction": "make the chorus bigger"},
        headers=auth("user_a"),
    )
    assert r.status_code == 200
    assert len(await calls("regeneration_router")) == 1

    async with get_sessionmaker()() as s:
        after = (await spend(s, isolated_settings())).llm
    assert after - before == pytest.approx(4 * PRICE, abs=1e-4)


async def test_a_failing_llm_is_a_readable_502_and_changes_nothing(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    async with get_sessionmaker()() as s:
        messages = await s.scalar(select(func.count()).select_from(SongMessage))
    providers.llm = FailingLLM()  # type: ignore[assignment]

    r = await say(client, auth, sid, "more reverb")
    assert r.status_code == 502
    body = r.json()
    assert body["code"] == "llm_failed"
    assert "no balance left" in body["detail"] and "Nothing was changed" in body["detail"]

    quote = await client.post(
        f"/v1/songs/{sid}/regenerate/plan", json={"instruction": "bigger"}, headers=auth("user_a")
    )
    assert quote.status_code == 502 and quote.json()["code"] == "llm_failed"

    async with get_sessionmaker()() as s:
        assert await s.scalar(select(func.count()).select_from(SongMessage)) == messages
    edits = (await client.get(f"/v1/songs/{sid}/edits", headers=auth("user_a"))).json()
    assert edits["batches"] == []
    assert await calls() == []


async def test_edits_say_they_stay_on_their_version(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    await master_lasts(sid, 180)
    assert (await say(client, auth, sid, "make it quieter")).json()["kind"] == "mix_edit"

    edits = (await client.get(f"/v1/songs/{sid}/edits", headers=auth("user_a"))).json()
    assert edits["version_number"] == 1
    assert edits["carries_over_to_new_versions"] is False
    assert "belong to version 1" in edits["scope_note"]

    body = (await say(client, auth, sid, "give it new drums")).json()
    proposal = body["regeneration"]
    assert proposal["edits_carry_over"] is False and proposal["edits_left_behind"] == 1
    assert "Your 1 mix edit stays on version 1" in body["reply"]

    # Confirming makes version 2, which starts with no edits; version 1 keeps its own.
    r = await client.post(
        f"/v1/songs/{sid}/regenerate",
        json={"instruction": "give it new drums", "entry_stage": proposal["entry_stage"]},
        headers=auth("user_a"),
    )
    assert r.status_code in (200, 201, 202)
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"
    fresh = (await client.get(f"/v1/songs/{sid}/edits", headers=auth("user_a"))).json()
    assert fresh["version_number"] == 2 and fresh["batches"] == []
