"""API -> DB -> worker job -> DB, end to end on mock providers and real Postgres."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from omu.audio_formats import sniff_audio
from omu.db.models import Asset
from omu.db.models.enums import AssetKind, AssetStatus
from omu.db.session import get_sessionmaker
from omu.providers.llm import MockLLM
from omu.providers.music import MockMusicGenerator
from omu.providers.registry import Providers
from tests.integration.conftest import ORIGIN, RecordingQueue, make_token, saas_only

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]
BODY = {
    "input": {
        "prompt": "Rainy neon drive, melancholic but driving",
        "lyrics": "Headlights blur, I'm holding on",
        "mood": {"valence": -0.4, "energy": 0.6, "texture": 0.8},
        "target_duration_s": 120,
    }
}


async def credits_of(client: AsyncClient, auth: Auth, who: str) -> int:
    r = await client.get("/v1/me", headers=auth(who))
    assert r.status_code == 200, r.text
    return int(r.json()["credits"])


# --- Auth ---------------------------------------------------------------------------------


@saas_only
async def test_requires_valid_session_token(client: AsyncClient) -> None:
    assert (await client.get("/v1/me")).status_code == 401
    assert (await client.get("/v1/me", headers={"Authorization": "Bearer junk"})).status_code == 401
    from cryptography.hazmat.primitives.asymmetric import rsa

    forged = make_token(
        "user_x", key=rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    assert (
        await client.get("/v1/me", headers={"Authorization": f"Bearer {forged}"})
    ).status_code == 401
    foreign = make_token("user_x", azp="https://evil.example")
    assert (
        await client.get("/v1/me", headers={"Authorization": f"Bearer {foreign}"})
    ).status_code == 401
    expired = make_token("user_x", exp_in=-120)
    assert (
        await client.get("/v1/me", headers={"Authorization": f"Bearer {expired}"})
    ).status_code == 401
    assert ORIGIN  # azp accepted for our origin (covered by every other test)


@saas_only
async def test_first_request_provisions_workspace_with_one_time_grant(
    client: AsyncClient, auth: Auth
) -> None:
    first = (await client.get("/v1/me", headers=auth("user_a"))).json()
    second = (await client.get("/v1/me", headers=auth("user_a"))).json()
    assert first["plan"] == "free" and first["credits"] == 15
    assert second == first  # same workspace, grant not repeated


@saas_only
async def test_concurrent_first_requests_provision_once(client: AsyncClient, auth: Auth) -> None:
    results = await asyncio.gather(
        *(client.get("/v1/me", headers=auth("user_race")) for _ in range(5))
    )
    bodies = [r.json() for r in results]
    assert all(r.status_code == 200 for r in results)
    assert len({b["workspace_id"] for b in bodies}) == 1
    assert await credits_of(client, auth, "user_race") == 15


# --- Create -> run -> regenerate ------------------------------------------------------------


async def test_full_song_lifecycle(
    client: AsyncClient,
    auth: Auth,
    queue: RecordingQueue,
    run_job: Any,
    providers: Providers,
    charged: bool,
) -> None:
    c = 1 if charged else 0  # personal mode: every run is free (D-040)
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    assert r.status_code == 202, r.text
    song_id, gen_id = r.json()["song_id"], uuid.UUID(r.json()["generation"]["id"])
    assert queue.enqueued == [gen_id]
    assert await credits_of(client, auth, "user_a") == 10 * c

    assert (await run_job(gen_id)).value == "succeeded"

    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_a"))).json()
    assert song["status"] == "ready"
    assert song["latest_generation_id"] == str(gen_id)
    assert [v["version_number"] for v in song["versions"]] == [1]
    assert [m["role"] for m in song["messages"]] == ["user", "assistant"]
    assert song["versions"][0]["duration_s"] is not None

    detail = (await client.get(f"/v1/generations/{gen_id}", headers=auth("user_a"))).json()
    assert detail["status"] == "succeeded"
    assert len(detail["stages"]) == 9
    assert len(detail["candidates"]) == 3
    assert all(c["overall_score"] is not None and c["audio_url"] for c in detail["candidates"])

    # Signed URL round-trip through the /files route (the player gets the MP3 preview of the
    # FLAC master, D-053), and tampering is rejected
    master_url = song["versions"][0]["master_url"]
    path = urlparse(master_url)
    assert path.path.endswith(".mp3")
    ok = await client.get(f"{path.path}?{path.query}")
    assert ok.status_code == 200 and sniff_audio(ok.content[:16]) == "audio/mpeg"
    bad = await client.get(f"{path.path}?{path.query[:-4]}beef")
    assert bad.status_code == 403

    # Regenerate in place: structure change re-enters at blueprint, same song id
    r = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"instruction": "make the chorus bigger"},
        headers=auth("user_a"),
    )
    assert r.status_code == 202, r.text
    regen = r.json()["generation"]
    assert regen["entry_stage"] == "blueprint" and regen["credits_reserved"] == 5 * c
    assert (await run_job(uuid.UUID(regen["id"]))).value == "succeeded"

    regen_detail = (
        await client.get(f"/v1/generations/{regen['id']}", headers=auth("user_a"))
    ).json()
    status_by_stage = {s["stage"]: s["status"] for s in regen_detail["stages"]}
    assert status_by_stage["direction"] == "inherited"
    assert status_by_stage["blueprint"] == "succeeded"

    # "Swap the take" by picking one: cheap (1 credit), no new GPU generation
    current_take = regen_detail["candidates"]
    selected_stage = next(s for s in regen_detail["stages"] if s["stage"] == "selection")
    other = next(
        c["index"] for c in current_take if c["index"] != selected_stage["output"]["selected_index"]
    )
    assert isinstance(providers.music, MockMusicGenerator)
    gpu_calls = len(providers.music.requests)
    r = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"preferred_candidate_index": other},
        headers=auth("user_a"),
    )
    assert r.status_code == 202, r.text
    assert r.json()["generation"]["credits_reserved"] == 1 * c
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"
    assert len(providers.music.requests) == gpu_calls

    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_a"))).json()
    assert song["id"] == song_id
    assert [v["version_number"] for v in song["versions"]] == [1, 2, 3]
    assert song["current_version_id"] == song["versions"][-1]["id"]
    assert await credits_of(client, auth, "user_a") == (15 - 5 - 5 - 1) * c
    songs = (await client.get("/v1/songs", headers=auth("user_a"))).json()
    assert len(songs) == 1  # regeneration never forked a new song


async def test_regenerate_rejected_while_generation_active(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    song_id = r.json()["song_id"]
    await run_job(uuid.UUID(r.json()["generation"]["id"]))
    first = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"instruction": "louder overall"},
        headers=auth("user_a"),
    )
    assert first.status_code == 202
    second = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"instruction": "more reverb"},
        headers=auth("user_a"),
    )
    assert second.status_code == 409


# --- Credits ----------------------------------------------------------------------------------


@saas_only
async def test_insufficient_credits_returns_402(client: AsyncClient, auth: Auth) -> None:
    for _ in range(3):
        assert (
            await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
        ).status_code == 202
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    assert r.status_code == 402
    assert r.json()["detail"] == {"error": "insufficient_credits", "needed": 5, "balance": 0}


@saas_only
async def test_concurrent_submissions_cannot_overspend(client: AsyncClient, auth: Auth) -> None:
    await credits_of(client, auth, "user_a")  # provision first
    results = await asyncio.gather(
        *(client.post("/v1/songs", json=BODY, headers=auth("user_a")) for _ in range(6))
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [202, 202, 202, 402, 402, 402]
    assert await credits_of(client, auth, "user_a") == 0


async def test_failed_generation_refunds_credits(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers, charged: bool
) -> None:
    full = 15 if charged else 0

    async def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("GPU worker unreachable")

    providers.music.generate = boom  # type: ignore[method-assign]
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    gen_id = r.json()["generation"]["id"]
    assert (await run_job(uuid.UUID(gen_id))).value == "failed"

    detail = (await client.get(f"/v1/generations/{gen_id}", headers=auth("user_a"))).json()
    assert detail["status"] == "failed" and detail["error_code"] == "stage_failed:generation"
    assert {s["stage"]: s["status"] for s in detail["stages"]}["generation"] == "failed"
    song = (await client.get(f"/v1/songs/{r.json()['song_id']}", headers=auth("user_a"))).json()
    assert song["status"] == "failed"
    assert await credits_of(client, auth, "user_a") == full
    # Re-delivering the job is a no-op (no double refund)
    assert (await run_job(uuid.UUID(gen_id))).value == "failed"
    assert await credits_of(client, auth, "user_a") == full


async def test_enqueue_failure_refunds_and_reports_503(
    client: AsyncClient, auth: Auth, queue: RecordingQueue, charged: bool
) -> None:
    queue.fail = True
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    assert r.status_code == 503
    assert await credits_of(client, auth, "user_a") == (15 if charged else 0)


# --- Tenant isolation -------------------------------------------------------------------------


@saas_only
async def test_workspaces_are_isolated(client: AsyncClient, auth: Auth, run_job: Any) -> None:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    song_id, gen_id = r.json()["song_id"], r.json()["generation"]["id"]
    await run_job(uuid.UUID(gen_id))

    assert (await client.get(f"/v1/songs/{song_id}", headers=auth("user_b"))).status_code == 404
    assert (
        await client.get(f"/v1/generations/{gen_id}", headers=auth("user_b"))
    ).status_code == 404
    assert (await client.get("/v1/songs", headers=auth("user_b"))).json() == []
    r = await client.post(
        f"/v1/songs/{song_id}/regenerate", json={"instruction": "x"}, headers=auth("user_b")
    )
    assert r.status_code == 404

    # user_b may not reference user_a's assets as a "reference track"
    async with get_sessionmaker()() as s:
        a_asset = await s.scalar(select(Asset.id).where(Asset.kind == AssetKind.MASTER))
        assert a_asset is not None
        await s.execute(
            Asset.__table__.update()
            .where(Asset.id == a_asset)
            .values(kind=AssetKind.REFERENCE_UPLOAD, status=AssetStatus.READY)
        )
        await s.commit()
    body = {"input": {**BODY["input"], "reference_asset_ids": [str(a_asset)]}}  # type: ignore[dict-item]
    assert (await client.post("/v1/songs", json=body, headers=auth("user_b"))).status_code == 422
    assert (await client.post("/v1/songs", json=body, headers=auth("user_a"))).status_code == 202


async def test_input_validation_rejects_bad_payloads(client: AsyncClient, auth: Auth) -> None:
    bad = [
        {"input": {"prompt": ""}},
        {"input": {"prompt": "x" * 2001}},
        {"input": {"prompt": "ok", "mood": {"valence": 3}}},
        {"input": {"prompt": "ok", "unexpected": 1}},
        {"input": {"prompt": "ok", "reference_asset_ids": [str(uuid.uuid4())] * 4}},
    ]
    for body in bad:
        r = await client.post("/v1/songs", json=body, headers=auth("user_a"))
        assert r.status_code == 422, body


# --- Regeneration quotes (no-charge plan, then confirm with the quoted stage) ----------------


async def _finished_song(client: AsyncClient, auth: Auth, run_job: Any, who: str = "user_a") -> str:
    r = await client.post("/v1/songs", json=BODY, headers=auth(who))
    await run_job(uuid.UUID(r.json()["generation"]["id"]))
    return str(r.json()["song_id"])


async def test_quote_is_free_and_confirm_reuses_the_quoted_stage(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers, charged: bool
) -> None:
    c = 1 if charged else 0
    song_id = await _finished_song(client, auth, run_job)
    me = (await client.get("/v1/me", headers=auth("user_a"))).json()
    assert me["costs"] == {"full_generation": 5, "cheap_regeneration": 1, "voice_training": 50}
    assert me["takes_per_song"] == 3
    before = me["credits"]

    q = await client.post(
        f"/v1/songs/{song_id}/regenerate/plan",
        json={"instruction": "make the chorus bigger"},
        headers=auth("user_a"),
    )
    assert q.status_code == 200, q.text
    assert q.json()["entry_stage"] == "blueprint" and q.json()["credits"] == 5 * c
    cheap = await client.post(
        f"/v1/songs/{song_id}/regenerate/plan",
        json={"instruction": "more reverb on the vocal"},
        headers=auth("user_a"),
    )
    assert cheap.json()["entry_stage"] == "mixing" and cheap.json()["credits"] == 1 * c
    assert (await client.get("/v1/me", headers=auth("user_a"))).json()["credits"] == before

    assert isinstance(providers.llm, MockLLM)
    router_calls = sum(t == "regeneration_router" for t, _ in providers.llm.calls)
    r = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"instruction": "make the chorus bigger", "entry_stage": "blueprint"},
        headers=auth("user_a"),
    )
    assert r.status_code == 202, r.text
    assert r.json()["generation"]["entry_stage"] == "blueprint"
    assert r.json()["generation"]["credits_reserved"] == 5 * c
    # confirm did not re-run the (nondeterministic) router: price matches the quote
    assert sum(t == "regeneration_router" for t, _ in providers.llm.calls) == router_calls
    assert (await client.get("/v1/me", headers=auth("user_a"))).json()["credits"] == before - 5 * c


@saas_only
async def test_quote_and_confirm_validation(client: AsyncClient, auth: Auth, run_job: Any) -> None:
    song_id = await _finished_song(client, auth, run_job)
    bad = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"instruction": "x", "entry_stage": "critic"},
        headers=auth("user_a"),
    )
    assert bad.status_code == 422
    other = await client.post(
        f"/v1/songs/{song_id}/regenerate/plan", json={"instruction": "x"}, headers=auth("user_b")
    )
    assert other.status_code == 404
    await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"instruction": "louder overall"},
        headers=auth("user_a"),
    )
    busy = await client.post(
        f"/v1/songs/{song_id}/regenerate/plan", json={"instruction": "x"}, headers=auth("user_a")
    )
    assert busy.status_code == 409


# --- Retry a failed run, and the library list's per-song summary --------------------------------


async def test_retry_resumes_from_the_failed_stage(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers, charged: bool
) -> None:
    c = 1 if charged else 0
    good_generate = providers.music.generate

    async def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("GPU worker unreachable")

    providers.music.generate = boom  # type: ignore[method-assign]
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    song_id, failed_id = r.json()["song_id"], r.json()["generation"]["id"]
    assert (await run_job(uuid.UUID(failed_id))).value == "failed"
    assert await credits_of(client, auth, "user_a") == 15 * c  # refunded

    providers.music.generate = good_generate  # type: ignore[method-assign]
    r = await client.post(f"/v1/songs/{song_id}/retry", headers=auth("user_a"))
    assert r.status_code == 202, r.text
    retry = r.json()["generation"]
    assert retry["entry_stage"] == "generation" and retry["parent_generation_id"] == failed_id
    assert retry["credits_reserved"] == 5 * c
    assert (await run_job(uuid.UUID(retry["id"]))).value == "succeeded"

    detail = (await client.get(f"/v1/generations/{retry['id']}", headers=auth("user_a"))).json()
    by_stage = {s["stage"]: s["status"] for s in detail["stages"]}
    assert by_stage["direction"] == "inherited" and by_stage["blueprint"] == "inherited"
    assert by_stage["generation"] == "succeeded"
    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_a"))).json()
    assert song["status"] == "ready" and [v["version_number"] for v in song["versions"]] == [1]
    assert await credits_of(client, auth, "user_a") == 10 * c


@saas_only
async def test_retry_rules(client: AsyncClient, auth: Auth, run_job: Any) -> None:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    song_id = r.json()["song_id"]
    busy = await client.post(f"/v1/songs/{song_id}/retry", headers=auth("user_a"))
    assert busy.status_code == 409  # still queued
    await run_job(uuid.UUID(r.json()["generation"]["id"]))
    nothing = await client.post(f"/v1/songs/{song_id}/retry", headers=auth("user_a"))
    assert nothing.status_code == 409  # latest run succeeded
    assert (
        await client.post(f"/v1/songs/{song_id}/retry", headers=auth("user_b"))
    ).status_code == 404


async def test_library_rows_carry_versions_master_and_latest_run(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    done = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    await run_job(uuid.UUID(done.json()["generation"]["id"]))
    queued = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))

    rows = {r["id"]: r for r in (await client.get("/v1/songs", headers=auth("user_a"))).json()}
    finished = rows[done.json()["song_id"]]
    assert finished["version_count"] == 1 and finished["current_version_number"] == 1
    assert finished["master_url"] and finished["duration_s"] is not None
    assert finished["latest_run"]["status"] == "succeeded"
    assert len(finished["latest_run"]["stages"]) == 9
    waiting = rows[queued.json()["song_id"]]
    assert waiting["version_count"] == 0 and waiting["master_url"] is None
    assert waiting["latest_run"]["status"] == "queued" and waiting["latest_run"]["stages"] == []


@saas_only
async def test_version_detail_explains_takes_plan_and_selection(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    song_id = r.json()["song_id"]
    await run_job(uuid.UUID(r.json()["generation"]["id"]))
    v1 = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_a"))).json()["versions"][0]
    assert v1["kind"] == "create" and v1["entry_stage"] == "direction"

    d1 = (
        await client.get(f"/v1/songs/{song_id}/versions/{v1['id']}", headers=auth("user_a"))
    ).json()
    assert d1["version_number"] == 1 and d1["selection_reason"] == "top_score"
    assert len(d1["takes"]) == 3 and all(t["audio_url"] for t in d1["takes"])
    assert d1["ranking"][0] == d1["selected_index"]
    assert d1["plan"]["bpm"] and d1["plan"]["sections"] and d1["master"]["target_lufs"]
    assert (
        d1["brief"]["genre"] and d1["mix"]["notes"] and d1["mix"]["stems"] == []
    )  # bus mix (D-055)

    # Swapping the take re-enters at selection: the new version chooses among v1's takes.
    other = next(t["index"] for t in d1["takes"] if t["index"] != d1["selected_index"])
    r = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"preferred_candidate_index": other},
        headers=auth("user_a"),
    )
    await run_job(uuid.UUID(r.json()["generation"]["id"]))
    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_a"))).json()
    v2 = song["versions"][1]
    assert v2["kind"] == "regenerate" and v2["entry_stage"] == "selection"
    d2 = (
        await client.get(f"/v1/songs/{song_id}/versions/{v2['id']}", headers=auth("user_a"))
    ).json()
    assert [t["id"] for t in d2["takes"]] == [t["id"] for t in d1["takes"]]
    assert d2["selected_index"] == other and d2["selection_reason"] == "user_choice"
    assert d2["plan"] == d1["plan"]  # inherited, not re-planned
    # Crew messages use the musician's words: takes count from 1, no stage names.
    notes = [m["content"] for m in song["messages"] if m["role"] == "assistant"]
    assert notes[-2] == f"Switching to take {other + 1}."
    assert notes[-1].endswith(f"Using take {other + 1}, as you asked.")
    assert not any("selection" in n or "top_score" in n for n in notes)

    # Scoped to the caller's workspace and to the song.
    assert (
        await client.get(f"/v1/songs/{song_id}/versions/{v1['id']}", headers=auth("user_b"))
    ).status_code == 404
    assert (
        await client.get(f"/v1/songs/{uuid.uuid4()}/versions/{v1['id']}", headers=auth("user_a"))
    ).status_code == 404


@saas_only
async def test_billing_statement_names_the_song_each_charge_paid_for(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    r = await client.post("/v1/songs", json={**BODY, "title": "Night Bus"}, headers=auth("user_a"))
    song_id = r.json()["song_id"]
    await run_job(uuid.UUID(r.json()["generation"]["id"]))
    lines = (await client.get("/v1/billing", headers=auth("user_a"))).json()["recent_ledger"]
    charge = next(x for x in lines if x["reason"] == "generation_reserve")
    assert charge["delta"] == -5 and charge["song_title"] == "Night Bus"
    assert charge["song_id"] == song_id and charge["generation_kind"] == "create"
    grant = next(x for x in lines if x["reason"] == "plan_grant")
    assert grant["song_title"] is None


async def test_me_reports_personal_and_auth_mode(
    client: AsyncClient, auth: Auth, mode: str
) -> None:
    me = (await client.get("/v1/me", headers=auth("user_a"))).json()
    assert (me["personal_mode"], me["auth_mode"]) == {
        "saas": (False, "clerk"),
        "personal": (True, "local"),
    }[mode]
