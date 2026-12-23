"""A whole song through the pipeline with the native DSP (D-055) instead of the mocks: real
analysis feeds the critic and the mixing agent, the mix is bus processing on the chosen take,
and the master lands on its loudness target under its true-peak ceiling. (Generation, the LLM
and separation are still mocks here.)"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from omu.db.models import Asset, StageOutput
from omu.db.models.enums import AssetKind, Stage
from omu.db.session import get_sessionmaker
from omu.pipeline.mock_responses import MOCK_RESPONDERS
from omu.providers.audio import MockStemSeparator, MockTranscriber
from omu.providers.dsp import NativeAudioAnalyzer, NativeAudioProcessor, decode, true_peak_db
from omu.providers.llm import MockLLM
from omu.providers.memory import InMemoryStyleMemory, MockEmbedder
from omu.providers.music import MockMusicGenerator
from omu.providers.registry import Providers
from omu.providers.storage import LocalFileStorage

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]


@pytest.fixture
def providers(tmp_path: Path) -> Providers:
    return Providers(
        llm=MockLLM(MOCK_RESPONDERS),
        music=MockMusicGenerator(max_seconds=6.0),
        storage=LocalFileStorage(tmp_path, "test-secret", "http://test"),
        separator=MockStemSeparator(),
        transcriber=MockTranscriber(),
        analyzer=NativeAudioAnalyzer(),
        processor=NativeAudioProcessor(),
        embedder=MockEmbedder(),
        memory=InMemoryStyleMemory(),
    )


async def test_song_with_native_dsp(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    body = {"input": {"prompt": "Warm neo-soul groove", "target_duration_s": 60}}
    r = await client.post("/v1/songs", json=body, headers=auth("user_a"))
    gen_id = uuid.UUID(r.json()["generation"]["id"])
    assert (await run_job(gen_id)).value == "succeeded"

    async with get_sessionmaker()() as s:
        stages = {
            o.stage: o
            for o in await s.scalars(select(StageOutput).where(StageOutput.generation_id == gen_id))
        }
        master = await s.scalar(select(Asset).where(Asset.kind == AssetKind.MASTER))
    plan = stages[Stage.MASTERING].output["plan"]
    measured = stages[Stage.MASTERING].output["measured_lufs"]
    assert measured is not None and abs(measured - plan["target_lufs"]) <= 0.5
    assert master is not None
    root = Path(providers.storage.root)  # type: ignore[attr-defined]
    mastered = decode((root / master.storage_key).read_bytes())
    assert true_peak_db(mastered) <= plan["true_peak_db"] + 0.05
    # The mix is the bus plan applied to the chosen take, recorded with the plan.
    mix_plan = stages[Stage.MIXING].output["plan"]
    assert mix_plan["stems"] == [] and mix_plan["compression"]["ratio"] == 2
    assert set(stages[Stage.MIXING].output["stem_asset_ids"]) == {
        "vocals",
        "drums",
        "bass",
        "other",
    }
