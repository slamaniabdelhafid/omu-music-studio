"""Personal mode (D-040): runs never charge, block or write ledger rows, and no Free grant is
written; tokens and timings are still recorded on every stage. Authenticated here with Clerk
tokens (PERSONAL_MODE=true + AUTH_MODE=clerk is a valid combination)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from omu.config import Settings
from omu.db.models import CreditLedgerEntry, StageOutput
from omu.db.models.enums import StageStatus
from omu.db.session import get_sessionmaker
from omu.providers.registry import Providers
from tests.integration.conftest import isolated_settings
from tests.integration.test_songs_api import BODY

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]


@pytest.fixture
def app_settings() -> Settings:
    return isolated_settings(personal_mode=True, auth_mode_setting="clerk")


async def ledger_rows() -> int:
    async with get_sessionmaker()() as s:
        return int(await s.scalar(select(func.count()).select_from(CreditLedgerEntry)) or 0)


async def test_provisioning_writes_no_free_grant(client: AsyncClient, auth: Auth) -> None:
    r = await client.get("/v1/me", headers=auth("user_p"))
    assert r.status_code == 200, r.text
    assert r.json()["credits"] == 0
    assert await ledger_rows() == 0


async def test_runs_are_free_and_never_blocked(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    # Balance is 0 (no grant), yet create, quote, revise and take-switch all go through.
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_p"))
    assert r.status_code == 202, r.text
    song_id, gen = r.json()["song_id"], r.json()["generation"]
    assert gen["credits_reserved"] == 0
    assert (await run_job(uuid.UUID(gen["id"]))).value == "succeeded"

    quote = await client.post(
        f"/v1/songs/{song_id}/regenerate/plan",
        json={"instruction": "make the chorus bigger"},
        headers=auth("user_p"),
    )
    assert quote.status_code == 200 and quote.json()["credits"] == 0
    r = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"instruction": "make the chorus bigger", "entry_stage": quote.json()["entry_stage"]},
        headers=auth("user_p"),
    )
    assert r.status_code == 202, r.text
    assert r.json()["generation"]["credits_reserved"] == 0
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"

    r = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"preferred_candidate_index": 1},
        headers=auth("user_p"),
    )
    assert r.status_code == 202, r.text
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"

    assert await ledger_rows() == 0
    assert (await client.get("/v1/me", headers=auth("user_p"))).json()["credits"] == 0


async def test_failure_and_retry_write_nothing_and_mention_no_credits(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    good_generate = providers.music.generate

    async def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("GPU worker unreachable")

    providers.music.generate = boom  # type: ignore[method-assign]
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_p"))
    song_id, failed_id = r.json()["song_id"], r.json()["generation"]["id"]
    assert (await run_job(uuid.UUID(failed_id))).value == "failed"
    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_p"))).json()
    last = song["messages"][-1]["content"]
    assert "Something went wrong" in last and "credit" not in last

    providers.music.generate = good_generate  # type: ignore[method-assign]
    r = await client.post(f"/v1/songs/{song_id}/retry", headers=auth("user_p"))
    assert r.status_code == 202, r.text
    assert r.json()["generation"]["credits_reserved"] == 0
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"
    assert await ledger_rows() == 0


async def test_enqueue_failure_message_mentions_no_credits(
    client: AsyncClient, auth: Auth, queue: Any
) -> None:
    queue.fail = True
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_p"))
    assert r.status_code == 503
    songs = (await client.get("/v1/songs", headers=auth("user_p"))).json()
    song = (await client.get(f"/v1/songs/{songs[0]['id']}", headers=auth("user_p"))).json()
    assert "credit" not in song["messages"][-1]["content"]
    assert await ledger_rows() == 0


async def test_stage_outputs_still_record_tokens_and_timings(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_p"))
    gen_id = uuid.UUID(r.json()["generation"]["id"])
    assert (await run_job(gen_id)).value == "succeeded"
    async with get_sessionmaker()() as s:
        rows = (
            await s.scalars(select(StageOutput).where(StageOutput.generation_id == gen_id))
        ).all()
    ran = [o for o in rows if o.status is StageStatus.SUCCEEDED]
    assert ran, "no stage ran"
    assert all(o.duration_ms is not None for o in ran)
    llm_stages = [o for o in ran if o.input_tokens is not None]
    assert llm_stages, "mock LLM usage was not recorded on any stage"
    assert all(o.output_tokens is not None for o in llm_stages)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/billing"),
        ("POST", "/v1/billing/checkout"),
        ("POST", "/v1/billing/portal"),
        ("POST", "/webhooks/stripe"),
    ],
)
async def test_billing_routes_are_not_mounted(
    client: AsyncClient, auth: Auth, method: str, path: str
) -> None:
    r = await client.request(method, path, headers=auth("user_p"), json={})
    assert r.status_code == 404, r.text
