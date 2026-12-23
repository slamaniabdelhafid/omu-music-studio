"""Local single-user auth (AUTH_MODE=local, D-041): no token, one built-in owner provisioned
race-safely, optional adoption of an existing workspace, and a loopback-only guard."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from omu.auth.principal import LOCAL_OWNER_ID, LocalOwnerMissing
from omu.config import Settings
from omu.db.models import CreditLedgerEntry, Song, User, Workspace, WorkspaceMember
from omu.db.session import get_sessionmaker
from omu.main import create_app
from omu.providers.registry import Providers
from tests.integration.conftest import RecordingQueue, isolated_settings
from tests.integration.test_songs_api import BODY

pytestmark = pytest.mark.integration


def local_settings(**overrides: Any) -> Settings:
    return isolated_settings(**{"personal_mode": True, "auth_mode_setting": "local", **overrides})


@pytest.fixture
def make_client(providers: Providers, queue: RecordingQueue) -> Callable[..., AsyncClient]:
    def _make(settings: Settings, client_host: str = "127.0.0.1") -> AsyncClient:
        app = create_app(settings, providers=providers, job_queue=queue)
        transport = ASGITransport(app=app, client=(client_host, 51000))
        return AsyncClient(transport=transport, base_url="http://test")

    return _make


@pytest.fixture
async def local(make_client: Callable[..., AsyncClient]) -> AsyncIterator[AsyncClient]:
    async with make_client(local_settings()) as c:
        yield c


async def counts() -> dict[str, int]:
    async with get_sessionmaker()() as s:
        return {
            name: int(await s.scalar(select(func.count()).select_from(model)) or 0)
            for name, model in [
                ("users", User),
                ("workspaces", Workspace),
                ("members", WorkspaceMember),
                ("ledger", CreditLedgerEntry),
            ]
        }


async def test_no_token_needed_and_me_reports_local(local: AsyncClient) -> None:
    r = await local.get("/v1/me")
    assert r.status_code == 200, r.text
    # A token, even a junk one, is ignored rather than rejected.
    assert (await local.get("/v1/me", headers={"Authorization": "Bearer junk"})).json() == r.json()


async def test_concurrent_first_requests_provision_exactly_one_owner(local: AsyncClient) -> None:
    results = await asyncio.gather(*(local.get("/v1/me") for _ in range(5)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert len({r.json()["workspace_id"] for r in results}) == 1
    assert await counts() == {"users": 1, "workspaces": 1, "members": 1, "ledger": 0}
    async with get_sessionmaker()() as s:
        assert await s.scalar(select(User.clerk_user_id)) == LOCAL_OWNER_ID


async def test_owner_is_reused_across_requests_and_apps(
    local: AsyncClient, make_client: Callable[..., AsyncClient]
) -> None:
    first = (await local.get("/v1/me")).json()["workspace_id"]
    async with make_client(local_settings()) as again:  # a restarted API
        assert (await again.get("/v1/me")).json()["workspace_id"] == first
    assert (await counts())["workspaces"] == 1


async def test_adopts_an_existing_workspace_without_writing(
    local: AsyncClient, make_client: Callable[..., AsyncClient], run_job: Any
) -> None:
    # An existing workspace with a song, made through the normal path.
    r = await local.post("/v1/songs", json=BODY)
    assert r.status_code == 202, r.text
    await run_job(uuid.UUID(r.json()["generation"]["id"]))
    ws = uuid.UUID((await local.get("/v1/me")).json()["workspace_id"])
    async with get_sessionmaker()() as s:
        # Make it look like a Clerk user's workspace, as in the owner's dev DB.
        user = await s.scalar(select(User))
        assert user is not None
        user.clerk_user_id = "user_3Kexample"
        await s.commit()
    before = await counts()

    adopted = local_settings(local_owner_workspace_id=ws)
    async with make_client(adopted) as c:
        me = (await c.get("/v1/me")).json()
        assert me["workspace_id"] == str(ws)
        songs = (await c.get("/v1/songs")).json()
        assert [x["id"] for x in songs] == [r.json()["song_id"]]
    assert await counts() == before  # nothing provisioned, nothing granted
    async with get_sessionmaker()() as s:
        assert await s.scalar(select(func.count()).select_from(Song)) == 1


async def test_unknown_workspace_refuses_startup_and_requests(
    make_client: Callable[..., AsyncClient], providers: Providers, queue: RecordingQueue
) -> None:
    bad = local_settings(local_owner_workspace_id=uuid.uuid4())
    app = create_app(bad, providers=providers, job_queue=queue)
    with pytest.raises(LocalOwnerMissing):
        async with app.router.lifespan_context(app):
            pass
    async with make_client(bad) as c:
        assert (await c.get("/v1/me")).status_code == 503
    assert (await counts())["workspaces"] == 0  # never falls back to a new workspace


async def test_non_loopback_clients_are_refused(make_client: Callable[..., AsyncClient]) -> None:
    async with make_client(local_settings(), client_host="10.0.0.5") as c:
        assert (await c.get("/v1/me")).status_code == 403
        assert (await c.get("/healthz")).status_code == 403
    async with make_client(local_settings(), client_host="::1") as c:
        assert (await c.get("/healthz")).status_code == 200
    assert (await counts())["users"] == 0


async def test_clerk_mode_has_no_guard_and_still_needs_a_token(
    make_client: Callable[..., AsyncClient],
) -> None:
    saas = local_settings(personal_mode=False, auth_mode_setting="clerk")
    async with make_client(saas, client_host="10.0.0.5") as c:
        assert (await c.get("/healthz")).status_code == 200
        # No verifier configured in this app: auth can't be satisfied, never bypassed.
        assert (await c.get("/v1/me")).status_code in (401, 503)
