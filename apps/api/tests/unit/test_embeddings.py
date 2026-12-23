"""Embedders (D-056): Voyage against a fake server, fastembed with a stand-in model (and, when
OMU_TEST_FASTEMBED=1, the real model, which downloads about 130 MB once)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from omu.providers.memory import EmbeddingError, LocalEmbedder, VoyageEmbedder, collection_name


def voyage(handler: Any) -> tuple[VoyageEmbedder, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append({"headers": dict(request.headers), "body": json.loads(request.content)})
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return VoyageEmbedder("voyage-test-key", "voyage-3", http_client=client), seen


async def test_voyage_returns_vectors_in_input_order() -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        data = [{"index": 1, "embedding": [0.0] * 1024}, {"index": 0, "embedding": [1.0] * 1024}]
        return httpx.Response(200, json={"data": data, "model": "voyage-3"})

    emb, seen = voyage(ok)
    vectors = await emb.embed(["first", "second"])
    assert [v[0] for v in vectors] == [1.0, 0.0]
    assert seen[0]["body"] == {"input": ["first", "second"], "model": "voyage-3"}
    assert seen[0]["headers"]["authorization"] == "Bearer voyage-test-key"
    assert emb.dimension == 1024


@pytest.mark.parametrize(
    ("status", "message"),
    [(401, "rejected the API key"), (429, "rate limit"), (500, r"failed \(500\)")],
)
async def test_voyage_errors_are_plain(status: int, message: str) -> None:
    emb, _ = voyage(lambda _r: httpx.Response(status, json={"detail": "x"}))
    with pytest.raises(EmbeddingError, match=message):
        await emb.embed(["a"])


async def test_voyage_rejects_a_wrong_vector_size() -> None:
    emb, _ = voyage(
        lambda _r: httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 3}]})
    )
    with pytest.raises(EmbeddingError, match="unexpected"):
        await emb.embed(["a"])


async def test_local_embedder_uses_its_model_off_the_event_loop() -> None:
    class Fake:
        def embed(self, texts: list[str]) -> Any:
            return ([float(len(t))] * 384 for t in texts)

    emb = LocalEmbedder()
    emb._model = Fake()
    assert emb.dimension == 384
    vectors = await emb.embed(["ab", "abcd"])
    assert [v[0] for v in vectors] == [2.0, 4.0]


def test_collection_names_separate_models_and_sizes() -> None:
    assert collection_name("omu_style_memory", "BAAI/bge-small-en-v1.5", 384) == (
        "omu_style_memory__baai_bge_small_en_v1_5__384"
    )
    assert collection_name("p", "voyage-3", 1024) != collection_name("p", "voyage-3", 512)


@pytest.mark.skipif(os.environ.get("OMU_TEST_FASTEMBED") != "1", reason="downloads ~130 MB; opt in")
async def test_real_fastembed_model(tmp_path: Path) -> None:
    emb = LocalEmbedder(cache_dir=str(tmp_path))
    near, far, query = await emb.embed(
        [
            "dusty boom-bap beat with a soul sample",
            "a mellow lo-fi hip hop loop",
            "orchestral film score",
        ]
    )
    assert len(near) == 384
    cos = lambda a, b: sum(x * y for x, y in zip(a, b, strict=True))  # noqa: E731 (vectors are unit length)
    assert cos(near, far) > cos(near, query)
