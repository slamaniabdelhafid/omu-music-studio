"""Qdrant-backed style memory (D-056) against the real Qdrant from docker-compose (and CI):
workspace isolation, survival across a restart, and the API and worker seeing the same memory.
The tests share one collection (creating one is slow on Docker for Windows) with fresh
workspace ids per test, and delete it at the end."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from qdrant_client import AsyncQdrantClient

from omu.config import get_settings
from omu.providers.memory import QdrantStyleMemory

pytestmark = pytest.mark.integration
DIM = 8


def vec(*hot: int) -> list[float]:
    v = [0.0] * DIM
    for i in hot:
        v[i] = 1.0
    norm = sum(x * x for x in v) ** 0.5
    return [x / norm for x in v]


@pytest.fixture(scope="session")
async def collection() -> AsyncIterator[str]:
    name = f"omu_test_style_memory__{uuid.uuid4().hex[:8]}__{DIM}"
    yield name
    admin = AsyncQdrantClient(url=get_settings().qdrant_url, timeout=90)
    if await admin.collection_exists(name):
        await admin.delete_collection(name)
    await admin.close()


def memory(collection: str) -> QdrantStyleMemory:
    return QdrantStyleMemory(get_settings().qdrant_url, collection, DIM)


async def test_search_never_crosses_workspaces(collection: str) -> None:
    mem = memory(collection)
    a, b = uuid.uuid4(), uuid.uuid4()
    await mem.upsert(a, uuid.uuid4(), vec(0), {"summary": "A's dusty boom-bap"})
    await mem.upsert(b, uuid.uuid4(), vec(0), {"summary": "B's identical taste"})
    hits = await mem.search(a, vec(0), limit=10)
    assert [h.payload["summary"] for h in hits] == ["A's dusty boom-bap"]
    assert "workspace_id" not in hits[0].payload
    assert await mem.search(uuid.uuid4(), vec(0)) == []
    await mem.close()


async def test_memory_survives_a_restart_and_is_shared_by_api_and_worker(collection: str) -> None:
    ws, item = uuid.uuid4(), uuid.uuid4()
    worker = memory(collection)  # the worker writes after a successful run
    await worker.upsert(ws, item, vec(1, 2), {"summary": "nostalgic chaabi-pop"})
    await worker.close()  # the process stops

    api = memory(collection)  # a fresh process (the API, or a restarted worker) reads it
    [hit] = await api.search(ws, vec(1, 2))
    assert (hit.id, hit.payload["summary"]) == (item, "nostalgic chaabi-pop")
    assert hit.score == pytest.approx(1.0, abs=1e-5)

    # An upsert of the same item replaces it rather than duplicating it.
    await api.upsert(ws, item, vec(3), {"summary": "now lo-fi"})
    hits = await api.search(ws, vec(3), limit=10)
    assert [h.payload["summary"] for h in hits] == ["now lo-fi"]
    await api.close()


async def test_ranking_follows_similarity(collection: str) -> None:
    mem = memory(collection)
    ws = uuid.uuid4()
    for i, hot in enumerate([(0,), (0, 1), (5,)]):
        await mem.upsert(ws, uuid.uuid4(), vec(*hot), {"summary": f"song {i}"})
    hits = await mem.search(ws, vec(0), limit=3)
    assert [h.payload["summary"] for h in hits] == ["song 0", "song 1", "song 2"]
    assert hits[0].score > hits[1].score > hits[2].score
    await mem.close()
