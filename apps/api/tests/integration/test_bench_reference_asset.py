"""D-156: the bench finds a reference uploaded in the app by its asset id (read-only)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from omu.db.models import Asset, Workspace
from omu.db.models.enums import AssetKind, AssetStatus
from omu.db.session import get_sessionmaker
from omu.services import gpu_bench

pytestmark = pytest.mark.integration


async def _asset(kind: AssetKind, status: AssetStatus) -> tuple[uuid.UUID, str]:
    async with get_sessionmaker()() as s, s.begin():
        ws = Workspace(name="bench refs")
        s.add(ws)
        await s.flush()
        key = f"ws/{ws.id}/{kind.value}/{uuid.uuid4()}.wav"
        a = Asset(
            workspace_id=ws.id, kind=kind, status=status, storage_key=key, content_type="audio/wav"
        )
        s.add(a)
        await s.flush()
        return a.id, key


async def test_a_ready_reference_upload_resolves_to_its_stored_file(
    database: None, tmp_path: Path
) -> None:
    asset_id, key = await _asset(AssetKind.REFERENCE_UPLOAD, AssetStatus.READY)
    async with get_sessionmaker()() as s:
        path = await gpu_bench.reference_asset_path(s, tmp_path, asset_id)
    assert path == tmp_path / key


@pytest.mark.parametrize(
    ("kind", "status", "why"),
    [
        (AssetKind.STEM, AssetStatus.READY, "not a reference"),
        (AssetKind.REFERENCE_UPLOAD, AssetStatus.PENDING_UPLOAD, "not ready"),
    ],
)
async def test_other_assets_are_refused(
    database: None, tmp_path: Path, kind: AssetKind, status: AssetStatus, why: str
) -> None:
    asset_id, _ = await _asset(kind, status)
    async with get_sessionmaker()() as s:
        with pytest.raises(gpu_bench.BenchError, match=why):
            await gpu_bench.reference_asset_path(s, tmp_path, asset_id)


async def test_an_unknown_asset_is_refused(database: None, tmp_path: Path) -> None:
    async with get_sessionmaker()() as s:
        with pytest.raises(gpu_bench.BenchError, match="no asset"):
            await gpu_bench.reference_asset_path(s, tmp_path, uuid.uuid4())
