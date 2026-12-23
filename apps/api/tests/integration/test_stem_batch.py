"""Batch stem separation (D-125) on mock-generated songs, with a stand-in "real" separator: the
plan, the switch to real stems (mixing output and Studio project), resuming, stopping at the first
error, and the original audio untouched."""

from __future__ import annotations

import importlib.util
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from omu.db.models import Asset, StageOutput, StudioProject
from omu.db.models.enums import Stage
from omu.db.session import get_sessionmaker
from omu.providers.audio import STEM_NAMES
from omu.providers.audio_utils import scale_wav
from omu.providers.registry import Providers
from omu.services import stem_batch
from tests.integration.test_ideas import song

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]


class FakeDemucs:
    """Stands in for the GPU separator: labelled as real, makes distinct stems."""

    NAME = "demucs"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def separate(self, audio: bytes) -> dict[str, bytes]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("the pod went away")
        return {name: scale_wav(audio, 0.25) for name in STEM_NAMES}


async def run_all(providers: Providers, todo: list[stem_batch.Candidate]) -> stem_batch.Outcome:
    return await stem_batch.run(
        get_sessionmaker(), providers, todo, rate_usd_per_hr=0.9, say=lambda _: None
    )


async def the_plan() -> stem_batch.Plan:
    async with get_sessionmaker()() as s:
        return await stem_batch.plan(s)


async def test_mock_stems_are_replaced_with_real_ones_and_nothing_original_changes(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    r = await client.post(f"/v1/songs/{sid}/studio", headers=auth("user_u"))
    before = r.json()
    assert before["stems"] == "mock"
    p = await the_plan()
    [c] = [c for c in p.todo if str(c.song_id) == sid]
    assert c.status == "mock" and c.source_label == "the chosen take"
    async with get_sessionmaker()() as s:
        source_bytes = (await s.get(Asset, c.source_asset_id)).sha256  # type: ignore[union-attr]
        old = {k: (await s.get(Asset, v)).sha256 for k, v in c.old_stems.items()}  # type: ignore[union-attr]

    providers.separator = FakeDemucs()
    out = await run_all(providers, [c])
    assert out.failed is None and [t for t, _ in out.done] == [c.title]
    assert out.cost_usd >= 0

    async with get_sessionmaker()() as s:
        mixing = await s.scalar(
            select(StageOutput).where(
                StageOutput.generation_id == c.generation_id, StageOutput.stage == Stage.MIXING
            )
        )
        new = {k: uuid.UUID(v) for k, v in mixing.output["stem_asset_ids"].items()}  # type: ignore[union-attr]
        assert set(new) == set(STEM_NAMES) and not set(new.values()) & set(c.old_stems.values())
        for v in new.values():
            assert (await s.get(Asset, v)).meta["separator"] == "demucs"  # type: ignore[union-attr]
        # The originals are still there, unchanged.
        assert (await s.get(Asset, c.source_asset_id)).sha256 == source_bytes  # type: ignore[union-attr]
        for k, v in c.old_stems.items():
            assert (await s.get(Asset, v)).sha256 == old[k]  # type: ignore[union-attr]
        project = await s.scalar(select(StudioProject).where(StudioProject.song_id == c.song_id))
        used = {cl["asset_id"] for t in project.data["tracks"] for cl in t["clips"]}  # type: ignore[union-attr]
        assert {str(v) for v in new.values()} <= used
        assert not {str(v) for v in c.old_stems.values()} & used
    after = (await client.post(f"/v1/songs/{sid}/studio", headers=auth("user_u"))).json()
    assert after["stems"] == "real" and after["revision"] == before["revision"] + 1

    # Resumable: a second plan skips it.
    again = await the_plan()
    assert all(str(x.song_id) != sid for x in again.todo) and c.title in again.real


async def test_the_first_error_stops_the_batch_and_switches_nothing(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    await song(client, auth, run_job)
    await song(client, auth, run_job)
    p = await the_plan()
    assert len(p.todo) == 2
    fake = FakeDemucs(fail=True)
    providers.separator = fake
    out = await run_all(providers, p.todo)
    assert out.done == [] and out.failed is not None and "the pod went away" in out.failed[1]
    assert fake.calls == 1  # stopped: the second song wasn't tried
    assert len((await the_plan()).todo) == 2  # nothing switched


def _script() -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "separate_stems.py"
    spec = importlib.util.spec_from_file_location("separate_stems", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["separate_stems"] = mod
    spec.loader.exec_module(mod)
    return mod


async def test_dry_run_lists_and_a_real_run_refuses_without_a_gpu(
    client: AsyncClient, auth: Auth, run_job: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    await song(client, auth, run_job)
    mod = _script()
    import argparse

    rc = await mod.main(argparse.Namespace(dry_run=True, yes=False, limit=None, rate=None))
    text = capsys.readouterr().out
    assert rc == 0 and "Songs to separate: 1" in text and "mock stems" in text
    assert "Dry run: nothing was changed." in text
    rc = await mod.main(argparse.Namespace(dry_run=False, yes=True, limit=None, rate=None))
    assert rc == 1 and "Refused: SEPARATION_PROVIDER is not demucs" in capsys.readouterr().out
    assert len((await the_plan()).todo) == 1
