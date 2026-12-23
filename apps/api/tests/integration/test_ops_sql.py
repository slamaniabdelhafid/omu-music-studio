"""The owner's SQL files in ops/sql, run with the real psql against a real Postgres (the CI job's).
They were only parsed before (D-164); this runs every one on the schema, and checks that each
undo file puts the records back the way they were. Nothing here calls RunPod."""

from __future__ import annotations

import asyncio
import os
import shutil
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from omu.config import get_settings
from omu.db.models import GpuPod, GpuSession, SpendReconciliation
from omu.db.session import get_sessionmaker
from omu.services import gpu_control
from tests.integration.conftest import isolated_settings

pytestmark = pytest.mark.integration

SQL = Path(__file__).resolve().parents[4] / "ops" / "sql"
POD = "q171njhudi2dc4"
STARTED = datetime(2026, 11, 19, 19, 40, tzinfo=UTC)
GONE = STARTED + timedelta(hours=2)
PSQL = shutil.which("psql")

# Locally psql may be missing (Windows); in CI it must not quietly skip.
needs_psql = pytest.mark.skipif(PSQL is None and not os.environ.get("CI"), reason="no psql here")


async def psql(name: str, **variables: str) -> str:
    assert PSQL is not None, "psql is needed in CI"
    url = get_settings().database_url.replace("postgresql+asyncpg", "postgresql")
    args = [PSQL, url, "-X", "-v", "ON_ERROR_STOP=1", "-f", str(SQL / name)]
    for k, v in variables.items():
        args += ["-v", f"{k}={v}"]
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    out, _ = await proc.communicate()
    text = out.decode()
    assert proc.returncode == 0, text
    assert "ERROR" not in text, text
    return text


def test_every_sql_file_is_covered_here() -> None:
    covered = {
        "gpu-open.sql",
        "stems.sql",
        "evaluation.sql",
        "pod-look.sql",
        "pod-undo-termination.sql",
        "pod-forget.sql",
        "reconcile-undo-last.sql",
        "studio-noise-song.sql",
        "studio-noise-keys.sql",
        "studio-noise-meta.sql",
        "studio-noise-layout.sql",
        "studio-noise-floors.sql",
    }
    assert {p.name for p in SQL.glob("*.sql")} == covered


@needs_psql
@pytest.mark.parametrize("name", ["gpu-open.sql", "stems.sql", "evaluation.sql"])
async def test_the_read_only_files_run_on_an_empty_database(name: str) -> None:
    await psql(name)


async def open_session() -> None:
    async with get_sessionmaker()() as s, s.begin():
        s.add(GpuSession(pod_id=POD, started_at=STARTED, hourly_rate_usd=Decimal("0.69")))


@needs_psql
async def test_gpu_open_lists_the_session_left_open_on_2026_11_19() -> None:
    await open_session()
    out = await psql("gpu-open.sql")
    assert POD in out
    out = await psql("pod-look.sql", pod=POD)
    assert "0.69" in out and "(1 row)" in out


@needs_psql
async def test_undo_termination_reopens_what_record_pod_closed() -> None:
    await open_session()
    async with get_sessionmaker()() as s:
        out = await gpu_control.record_pod(
            s, isolated_settings(), POD, created=STARTED, terminated=GONE, note="by hand"
        )
    assert out.code == 0
    text = await psql("pod-undo-termination.sql", pod=POD)
    assert "Sessions opened again" in text and POD in text
    async with get_sessionmaker()() as s:
        sess = await s.scalar(select(GpuSession).where(GpuSession.pod_id == POD))
        pod = await s.scalar(select(GpuPod).where(GpuPod.pod_id == POD))
    assert sess is not None and sess.stopped_at is None and sess.stopped_by is None
    assert sess.cost_usd is None
    assert pod is not None and pod.terminated_on is None
    # The pod was added by the command (no row before): forget it, as the doc says.
    await psql("pod-forget.sql", pod=POD)
    async with get_sessionmaker()() as s:
        assert await s.scalar(select(GpuPod).where(GpuPod.pod_id == POD)) is None
        assert await s.scalar(select(GpuSession).where(GpuSession.pod_id == POD)) is not None


@needs_psql
async def test_undo_termination_leaves_sessions_stopped_by_others_alone() -> None:
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            GpuSession(
                pod_id=POD,
                started_at=STARTED - timedelta(days=1),
                stopped_at=STARTED - timedelta(hours=20),
                stopped_by="idle_pc",
                hourly_rate_usd=Decimal("0.69"),
                cost_usd=Decimal("2.76"),
            )
        )
    await psql("pod-undo-termination.sql", pod=POD)
    async with get_sessionmaker()() as s:
        sess = await s.scalar(select(GpuSession).where(GpuSession.pod_id == POD))
    assert sess is not None and sess.stopped_by == "idle_pc" and sess.stopped_at is not None


@needs_psql
async def test_reconcile_undo_removes_only_the_newest_reading() -> None:
    async with get_sessionmaker()() as s:
        for day, left in ((18, 15.0), (20, 12.5)):
            out = await gpu_control.reconcile(
                s,
                isolated_settings(),
                credit_start=25.0,
                credit_left=left,
                as_of=datetime(2026, 11, day, 12, tzinfo=UTC),
            )
            assert out.code == 0
    text = await psql("reconcile-undo-last.sql")
    assert "12.5" in text
    async with get_sessionmaker()() as s:
        rows = (await s.scalars(select(SpendReconciliation.credit_left_usd))).all()
    assert [float(x) for x in rows] == [15.0]


async def studio_song(title: str = "Pluie en ville") -> tuple[str, str, str]:
    """A song with a Studio project, a recorded take and two processed versions of it (D-174)."""
    import uuid

    from omu.db.models import Asset, Song, StudioProject, Workspace
    from omu.db.models.enums import AssetKind, AssetStatus

    async with get_sessionmaker()() as s, s.begin():
        ws = Workspace(name="noise test")
        s.add(ws)
        await s.flush()
        song = Song(workspace_id=ws.id, title=title)
        s.add(song)
        await s.flush()
        sp = StudioProject(
            workspace_id=ws.id,
            song_id=song.id,
            schema_version=1,
            data={"tracks": [{"name": "Vocal"}]},
        )
        s.add(sp)
        await s.flush()
        raw = Asset(
            workspace_id=ws.id,
            kind=AssetKind.VOICE_TAKE,
            status=AssetStatus.READY,
            storage_key=f"ws/{uuid.uuid4().hex}/take.wav",
            content_type="audio/wav",
            meta={},
        )
        s.add(raw)
        await s.flush()
        for op, inst in (("ai_mix", -11.0), ("ai_master", -11.0), ("clean", None)):
            s.add(
                Asset(
                    workspace_id=ws.id,
                    kind=AssetKind.STUDIO_PROCESSED,
                    status=AssetStatus.READY,
                    storage_key=f"ws/{uuid.uuid4().hex}/{op}.wav",
                    content_type="audio/wav",
                    source_asset_id=raw.id,
                    meta={
                        "operation": op,
                        "label": op,
                        "project_id": str(sp.id),
                        "ai": False,
                        "vocal": {"noise_floor_db": -78.0, "peak_db": -31.0, "lufs": -36.0},
                        "instrumental": {"lufs": inst},
                        "chain": ["x"],
                        "params": {"level_vs_instrumental_db": 1.0},
                    },
                )
            )
        other = Asset(
            workspace_id=ws.id,
            kind=AssetKind.MIX,
            status=AssetStatus.READY,
            storage_key=f"ws/{uuid.uuid4().hex}/song-mix.wav",
            content_type="audio/wav",
            meta={},
        )
        s.add(other)
    return raw.storage_key, str(sp.id), other.storage_key


@needs_psql
async def test_studio_noise_files_list_only_the_songs_takes_and_versions() -> None:
    raw_key, _, other_key = await studio_song()
    song = await psql("studio-noise-song.sql", title="pluie en ville")
    import re

    assert "Pluie en ville" in song and re.search(r"\|\s+1\s+\|\s+3\s+\|", song), song
    keys = (await psql("studio-noise-keys.sql", title="Pluie en ville")).split()
    keys = [k for k in keys if k.startswith("ws/")]
    assert raw_key in keys and len(keys) == 4 and other_key not in keys
    meta = await psql("studio-noise-meta.sql", title="Pluie en ville")
    rows = meta.strip().splitlines()
    assert rows[0].startswith("id,source_asset_id,created_at,operation"), meta
    assert len(rows) == 4 and "-78" in meta, meta  # the header and the three versions
    layout = await psql("studio-noise-layout.sql", title="Pluie en ville")
    assert '"Vocal"' in layout
    assert "ws/" not in (await psql("studio-noise-keys.sql", title="another song"))


@needs_psql
async def test_studio_noise_floors_estimates_the_lift_for_every_song() -> None:
    await studio_song()
    out = await psql("studio-noise-floors.sql")
    # AI Mix: -11 + 1 - (-36) = 26 -> capped at 24; -78 + 24 = -54: likely audible.
    assert "ai_mix" in out and "24.0" in out and "-54.0" in out and "likely audible" in out
    # AI Master: -11 clamped to -11 (inside -16..-9); -11 - (-36) = 25 -> 24.
    assert out.count("likely audible") == 2
    # Clean has no loudness step: no lift, no estimate (it once got 24 dB from a NULL).
    clean_row = next(line for line in out.splitlines() if "| clean" in line)
    assert "24.0" not in clean_row and "likely" not in clean_row, clean_row
