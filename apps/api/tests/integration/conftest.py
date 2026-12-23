"""Integration fixtures: real Postgres (omu_test), real JWT verification with a test key,
mock providers, and a recording job queue (jobs are executed explicitly by the tests)."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import asyncpg
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text

import omu.db.models  # noqa: F401
from omu.auth.clerk import ClerkVerifier
from omu.config import Settings, get_settings
from omu.db.base import Base
from omu.db.session import get_engine, get_sessionmaker
from omu.main import create_app
from omu.pipeline.mock_responses import MOCK_RESPONDERS
from omu.providers.audio import (
    MockAudioAnalyzer,
    MockAudioProcessor,
    MockStemSeparator,
    MockTranscriber,
)
from omu.providers.llm import MockLLM
from omu.providers.memory import InMemoryStyleMemory, MockEmbedder
from omu.providers.music import MockMusicGenerator
from omu.providers.registry import Providers
from omu.providers.storage import LocalFileStorage
from omu.worker.jobs import execute_generation

pytestmark = pytest.mark.integration

ISSUER = "https://clerk.test.example"
ORIGIN = "http://localhost:3000"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(sub: str, *, azp: str | None = ORIGIN, key: Any = _KEY, exp_in: int = 60) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": sub,
        "iss": ISSUER,
        "iat": now,
        "nbf": now,
        "exp": now + exp_in,
    }
    if azp:
        claims["azp"] = azp
    return jwt.encode(claims, key, algorithm="RS256")


class RecordingQueue:
    def __init__(self) -> None:
        self.enqueued: list[uuid.UUID] = []
        self.tasks: list[tuple[str, uuid.UUID]] = []
        self.fail = False

    async def enqueue_generation(self, generation_id: uuid.UUID) -> str:
        if self.fail:
            raise ConnectionError("redis down")
        self.enqueued.append(generation_id)
        return f"generation:{generation_id}"

    async def enqueue_task(self, name: str, item_id: uuid.UUID) -> str:
        if self.fail:
            raise ConnectionError("redis down")
        self.tasks.append((name, item_id))
        return f"{name}:{item_id}"


@pytest.fixture(scope="session")
async def database() -> AsyncIterator[None]:
    url = get_settings().database_url
    assert url.endswith("/omu_test"), url  # never run destructive fixtures elsewhere
    admin_dsn = url.replace("postgresql+asyncpg", "postgresql").rpartition("/")[0] + "/postgres"
    conn = await asyncpg.connect(admin_dsn)
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = 'omu_test'"):
            await conn.execute("CREATE DATABASE omu_test")
    finally:
        await conn.close()
    async with get_engine().begin() as c:
        await c.run_sync(Base.metadata.drop_all)
        await c.run_sync(Base.metadata.create_all)
    yield
    await get_engine().dispose()


@pytest.fixture(autouse=True)
async def clean_tables(database: None) -> AsyncIterator[None]:
    yield
    names = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with get_engine().begin() as c:
        await c.execute(text(f"TRUNCATE {names} CASCADE"))


@pytest.fixture
def providers(tmp_path: Path) -> Providers:
    return Providers(
        llm=MockLLM(MOCK_RESPONDERS),
        music=MockMusicGenerator(max_seconds=0.25),
        storage=LocalFileStorage(tmp_path, "test-secret", "http://test"),
        separator=MockStemSeparator(),
        transcriber=MockTranscriber(),
        analyzer=MockAudioAnalyzer(),
        processor=MockAudioProcessor(),
        embedder=MockEmbedder(),
        memory=InMemoryStyleMemory(),
    )


@pytest.fixture
def queue() -> RecordingQueue:
    return RecordingQueue()


def isolated_settings(**overrides: Any) -> Settings:
    """Settings for a test app. Starts from the environment (database etc.) but pins values a
    developer's own .env may carry that must never reach tests: every provider is a mock and
    every paid-service key is blanked (Stripe, DeepSeek, the GPU, RunPod, Voyage), and
    LOCAL_OWNER_WORKSPACE_ID (a workspace in the dev database, not the test one) is cleared."""
    return get_settings().model_copy(update={**_PINNED, **overrides})


# A developer's .env may select real providers (DeepSeek, local storage, Qdrant, the GPU):
# tests always start from mocks and opt in explicitly. No test may reach a paid service.
_PINNED: dict[str, Any] = {
    "stripe_secret_key": SecretStr(""),
    "local_owner_workspace_id": None,
    "llm_provider": "mock",
    "music_provider": "mock",
    "storage_provider": "mock",
    "separation_provider": "mock",
    "stt_provider": "mock",
    "embeddings_provider": "mock",
    "vector_provider": "mock",
    "audio_dsp_provider": "mock",
    "voice_provider": "off",
    "anthropic_api_key": SecretStr(""),
    "ace_step_api_key": SecretStr(""),
    "runpod_api_key": SecretStr(""),
    "voyage_api_key": SecretStr(""),
    "runpod_pod_id": "",
    # Spend and GPU-guard settings at their documented defaults, whatever .env says.
    "spend_cap_usd": 20.0,
    "spend_ask_usd": 15.0,
    "spend_extra_usd": 0.0,
    "gpu_idle_stop_minutes": 30,
    "gpu_guard_enabled": True,  # the PC's .env sets it false (D-067)
    "gpu_setup_idle_minutes": 45,
    "gpu_max_session_minutes": 180,
    "gpu_session_cap_grace_minutes": 15,
    "gpu_guard_terminate": False,
    "gpu_session_limit_usd": None,
    "gpu_guard_interval_minutes": 5,
    "network_volume_usd_per_gb_month": 0.07,
    "stopped_pod_usd_per_hour": None,
}


# The two modes every `client` test runs in: SaaS (Clerk tokens, credits, billing) and
# personal (no login, no credits; D-040/D-041). In personal mode the `auth` headers are
# ignored and every request is the one local owner.
MODES: dict[str, dict[str, Any]] = {
    "saas": {"personal_mode": False, "auth_mode_setting": "clerk"},
    "personal": {"personal_mode": True, "auth_mode_setting": "local"},
}
# For tests that need two users or Clerk tokens, which local mode doesn't have.
saas_only = pytest.mark.parametrize("mode", ["saas"], indirect=True)


@pytest.fixture(params=list(MODES))
def mode(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def charged(mode: str) -> bool:
    """Whether runs cost credits in this mode."""
    return mode == "saas"


@pytest.fixture
def app_settings(mode: str) -> Settings:
    return isolated_settings(**MODES[mode])


@pytest.fixture
async def client(
    providers: Providers, queue: RecordingQueue, app_settings: Settings
) -> AsyncIterator[AsyncClient]:
    verifier = ClerkVerifier(
        issuer=ISSUER, authorized_parties=[ORIGIN], key_resolver=lambda _t: _KEY.public_key()
    )
    app = create_app(app_settings, providers=providers, verifier=verifier, job_queue=queue)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def auth() -> Callable[[str], dict[str, str]]:
    return lambda sub: {"Authorization": f"Bearer {make_token(sub)}"}


@pytest.fixture
def run_job(providers: Providers) -> Callable[[uuid.UUID], Any]:
    async def _run(generation_id: uuid.UUID) -> Any:
        return await execute_generation(
            generation_id,
            sessionmaker=get_sessionmaker(),
            providers=providers,
            candidates_per_generation=3,
        )

    return _run
