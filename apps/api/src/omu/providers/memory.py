"""Embeddings (Voyage in prod) and the style-memory vector store (Qdrant in prod)."""

from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol


class Embedder(Protocol):
    dimension: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class MockEmbedder:
    """Hash-based bag-of-words vectors: deterministic, and texts sharing words land closer."""

    dimension = 64

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * self.dimension
            for word in text.lower().split():
                h = hashlib.sha256(word.encode()).digest()
                vec[h[0] % self.dimension] += 1.0 if h[1] % 2 else -1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out


@dataclass(frozen=True)
class MemoryHit:
    id: uuid.UUID
    score: float
    payload: dict[str, Any]


class StyleMemory(Protocol):
    """Per-workspace vector memory. Every call is scoped by workspace_id — never global."""

    async def upsert(
        self,
        workspace_id: uuid.UUID,
        item_id: uuid.UUID,
        vector: list[float],
        payload: dict[str, Any],
    ) -> None: ...

    async def search(
        self, workspace_id: uuid.UUID, vector: list[float], limit: int = 5
    ) -> list[MemoryHit]: ...


@dataclass
class InMemoryStyleMemory:
    items: dict[uuid.UUID, dict[uuid.UUID, tuple[list[float], dict[str, Any]]]] = field(
        default_factory=dict
    )

    async def upsert(
        self,
        workspace_id: uuid.UUID,
        item_id: uuid.UUID,
        vector: list[float],
        payload: dict[str, Any],
    ) -> None:
        self.items.setdefault(workspace_id, {})[item_id] = (vector, payload)

    async def search(
        self, workspace_id: uuid.UUID, vector: list[float], limit: int = 5
    ) -> list[MemoryHit]:
        hits = [
            MemoryHit(item_id, sum(a * b for a, b in zip(vector, v, strict=True)), payload)
            for item_id, (v, payload) in self.items.get(workspace_id, {}).items()
        ]
        return sorted(hits, key=lambda h: h.score, reverse=True)[:limit]


# --- Real providers (D-056) -------------------------------------------------------------------


class LocalEmbedder:
    """Embeddings on this PC's CPU with fastembed (Apache-2.0; ONNX Runtime, no torch).
    BAAI/bge-small-en-v1.5 (MIT): 384 dimensions, about 130 MB, downloaded once into
    `cache_dir`. The brief names sentence-transformers for the local fallback; fastembed runs
    the same model without installing about 2 GB of torch (D-056)."""

    def __init__(self, model: str = "BAAI/bge-small-en-v1.5", cache_dir: str | None = None) -> None:
        self.model_name = model
        self._cache_dir = cache_dir
        self._model: Any = None
        self.dimension = 384 if model == "BAAI/bge-small-en-v1.5" else 0

    def _load(self) -> Any:
        if self._model is None:
            from fastembed import TextEmbedding  # imported lazily: it loads ONNX Runtime

            self._model = TextEmbedding(self.model_name, cache_dir=self._cache_dir)
            if not self.dimension:
                self.dimension = len(next(iter(self._model.embed(["probe"]))))
        return self._model

    def _embed_sync(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in v] for v in self._load().embed(texts)]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        import asyncio

        return await asyncio.to_thread(self._embed_sync, texts)


class EmbeddingError(RuntimeError):
    pass


class VoyageEmbedder:
    """Voyage AI embeddings (voyage-3, 1024 dimensions) over its HTTP API. Not verified against
    the real service: there is no Voyage key yet (D-056); tested against a fake server."""

    URL = "https://api.voyageai.com/v1/embeddings"
    DIMENSIONS: ClassVar[dict[str, int]] = {
        "voyage-3": 1024,
        "voyage-3-lite": 512,
        "voyage-3-large": 1024,
    }

    def __init__(
        self,
        api_key: str,
        model: str = "voyage-3",
        *,
        timeout_s: float = 30.0,
        http_client: Any = None,  # httpx.AsyncClient; tests inject a mock transport
    ) -> None:
        import httpx

        self.model = model
        self.dimension = self.DIMENSIONS.get(model, 1024)
        self._key = api_key
        self._client = http_client or httpx.AsyncClient(timeout=timeout_s)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        import httpx

        if not texts:
            return []
        try:
            r = await self._client.post(
                self.URL,
                headers={"Authorization": f"Bearer {self._key}"},
                json={"input": texts, "model": self.model},
            )
        except httpx.HTTPError as exc:
            raise EmbeddingError(f"could not reach Voyage: {type(exc).__name__}") from None
        if r.status_code == 401:
            raise EmbeddingError("Voyage rejected the API key (401)")
        if r.status_code == 429:
            raise EmbeddingError("Voyage rate limit reached (429)")
        if r.status_code >= 400:
            raise EmbeddingError(f"Voyage request failed ({r.status_code})")
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        vectors = [[float(x) for x in d["embedding"]] for d in data]
        if len(vectors) != len(texts) or any(len(v) != self.dimension for v in vectors):
            raise EmbeddingError("Voyage returned an unexpected number or size of vectors")
        return vectors


def collection_name(prefix: str, embedder_id: str, dimension: int) -> str:
    """One collection per embedder and dimension, so vectors of different models never mix."""
    slug = "".join(c if c.isalnum() else "_" for c in embedder_id.lower()).strip("_")
    return f"{prefix}__{slug}__{dimension}"


class QdrantStyleMemory:
    """Per-workspace style memory in Qdrant (D-056), shared by the API and the worker and kept
    across restarts. Every point carries its workspace id; every search filters on it."""

    def __init__(self, url: str, collection: str, dimension: int, client: Any = None) -> None:
        from qdrant_client import AsyncQdrantClient

        self.collection = collection
        self.dimension = dimension
        # Creating a collection took 30-40 s on Docker Desktop for Windows (measured), far
        # past the client's 5 s default; it happens once per embedder.
        self._client = client or AsyncQdrantClient(url=url, timeout=90)
        self._ready = False

    async def _ensure(self) -> None:
        if self._ready:
            return
        from qdrant_client import models

        if not await self._client.collection_exists(self.collection):
            try:
                await self._client.create_collection(
                    self.collection,
                    vectors_config=models.VectorParams(
                        size=self.dimension, distance=models.Distance.COSINE
                    ),
                )
            except Exception:
                # Another process (API or worker) may have created it a moment earlier.
                if not await self._client.collection_exists(self.collection):
                    raise
            await self._client.create_payload_index(
                self.collection, "workspace_id", models.PayloadSchemaType.KEYWORD
            )
        self._ready = True

    async def upsert(
        self,
        workspace_id: uuid.UUID,
        item_id: uuid.UUID,
        vector: list[float],
        payload: dict[str, Any],
    ) -> None:
        from qdrant_client import models

        await self._ensure()
        point = models.PointStruct(
            id=str(item_id), vector=vector, payload={**payload, "workspace_id": str(workspace_id)}
        )
        await self._client.upsert(self.collection, points=[point], wait=True)

    async def search(
        self, workspace_id: uuid.UUID, vector: list[float], limit: int = 5
    ) -> list[MemoryHit]:
        from qdrant_client import models

        await self._ensure()
        only_this_workspace = models.Filter(
            must=[
                models.FieldCondition(
                    key="workspace_id", match=models.MatchValue(value=str(workspace_id))
                )
            ]
        )
        result = await self._client.query_points(
            self.collection, query=vector, query_filter=only_this_workspace, limit=limit
        )
        return [
            MemoryHit(
                uuid.UUID(str(p.id)),
                float(p.score),
                {k: v for k, v in (p.payload or {}).items() if k != "workspace_id"},
            )
            for p in result.points
        ]

    async def close(self) -> None:
        await self._client.close()
