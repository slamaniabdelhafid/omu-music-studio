"""The orphan sweep (D-053): find only reads; apply removes only what still qualifies.
Runs on the test's temporary storage folder and omu_test, never on real data."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select, text, update

from omu.db.models import Asset, Generation, Song, SongVersion
from omu.db.models.enums import AssetKind, AssetStatus, JobStatus
from omu.db.session import get_sessionmaker
from omu.providers.registry import Providers
from omu.services import sweep

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]
BODY = {"input": {"prompt": "Rainy neon drive", "target_duration_s": 60}}


def root_of(providers: Providers) -> Path:
    return Path(providers.storage.root)  # type: ignore[attr-defined]


def write(root: Path, rel: str, data: bytes = b"x" * 10) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(data)


def exists(root: Path, rel: str) -> bool:
    return (root / rel).is_file()


async def song(client: AsyncClient, auth: Auth, run_job: Any) -> uuid.UUID:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"
    return uuid.UUID(r.json()["song_id"])


async def statuses() -> dict[uuid.UUID, AssetStatus]:
    async with get_sessionmaker()() as s:
        return dict((await s.execute(select(Asset.id, Asset.status))).all())


async def test_find_reports_every_category_and_deletes_nothing(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    root = root_of(providers)
    keep = await song(client, auth, run_job)
    dead = await song(client, auth, run_job)
    async with get_sessionmaker()() as s, s.begin():
        # A run that failed after writing audio, with no version (its song never got one).
        await s.execute(
            update(Generation).where(Generation.song_id == dead).values(status=JobStatus.FAILED)
        )
        await s.execute(update(Song).where(Song.id == dead).values(current_version_id=None))
        await s.execute(delete(SongVersion).where(SongVersion.song_id == dead))
        dead_assets = list(
            await s.scalars(select(Asset.id).join(Generation).where(Generation.song_id == dead))
        )
    write(root, "ws/x/candidate_audio/orphan.flac")
    write(root, "ws/x/candidate_audio/.half.flac.0123.tmp")
    pending = (
        await client.post(
            "/v1/uploads",
            json={
                "kind": "reference_upload",
                "filename": "r.wav",
                "content_type": "audio/wav",
                "size_bytes": 10,
            },
            headers=auth("user_a"),
        )
    ).json()
    async with get_sessionmaker()() as s, s.begin():
        await s.execute(
            text("UPDATE assets SET created_at = now() - interval '25 hours' WHERE id = :id"),
            {"id": pending["asset"]["id"]},
        )
    before = await statuses()

    items = await sweep.find(get_sessionmaker(), root)

    by_cat: dict[str, set[str]] = {}
    for i in items:
        by_cat.setdefault(i.category, set()).add(i.path)
    assert by_cat["orphan_file"] == {
        "ws/x/candidate_audio/orphan.flac",
        "ws/x/candidate_audio/.half.flac.0123.tmp",
    }
    [stale] = [i for i in items if i.category == "stale_upload"]
    assert stale.asset_id == pending["asset"]["id"]
    assert {uuid.UUID(i.asset_id or "") for i in items if i.category == "failed_run_audio"} == set(
        dead_assets
    )
    # The healthy song's files are never listed, and nothing changed.
    async with get_sessionmaker()() as s:
        healthy = set(
            await s.scalars(
                select(Asset.storage_key).join(Generation).where(Generation.song_id == keep)
            )
        )
    assert not healthy & {i.path for i in items}
    assert await statuses() == before
    assert exists(root, "ws/x/candidate_audio/orphan.flac")


async def test_apply_removes_only_items_that_still_qualify(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    root = root_of(providers)
    await song(client, auth, run_job)
    write(root, "ws/x/stem/orphan-a.flac")
    write(root, "ws/x/stem/orphan-b.flac")
    items = await sweep.find(get_sessionmaker(), root)
    assert {i.path for i in items} == {"ws/x/stem/orphan-a.flac", "ws/x/stem/orphan-b.flac"}

    # Between the dry run and the apply, orphan-b gets claimed by a real asset row.
    async with get_sessionmaker()() as s, s.begin():
        ws = await s.scalar(select(Asset.workspace_id).limit(1))
        s.add(
            Asset(
                workspace_id=ws,
                kind=AssetKind.STEM,
                status=AssetStatus.READY,
                storage_key="ws/x/stem/orphan-b.flac",
                content_type="audio/flac",
            )
        )
    traversal = sweep.SweepItem("orphan_file", "../outside.txt", 1, "forged")
    result = await sweep.apply(get_sessionmaker(), root, [*items, traversal])

    assert [i.path for i in result.removed] == ["ws/x/stem/orphan-a.flac"]
    skipped = {i.path: why for i, why in result.skipped}
    assert skipped["ws/x/stem/orphan-b.flac"] == "an asset row uses this file now"
    assert "outside the storage folder" in skipped["../outside.txt"]
    assert not exists(root, "ws/x/stem/orphan-a.flac") and exists(root, "ws/x/stem/orphan-b.flac")


async def test_apply_marks_removed_run_audio_and_spares_a_reused_take(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    root = root_of(providers)
    dead = await song(client, auth, run_job)
    async with get_sessionmaker()() as s, s.begin():
        await s.execute(
            update(Generation).where(Generation.song_id == dead).values(status=JobStatus.FAILED)
        )
    # The song's version still uses its mix, master and chosen take: those must survive.
    items = await sweep.find(get_sessionmaker(), root)
    assert {i.category for i in items} == {"failed_run_audio"}
    result = await sweep.apply(get_sessionmaker(), root, items)
    async with get_sessionmaker()() as s:
        version = await s.scalar(select(SongVersion).where(SongVersion.song_id == dead))
        assert version is not None
        for asset_id in (version.mix_asset_id, version.master_asset_id):
            asset = await s.get(Asset, asset_id)
            assert asset is not None and asset.status is AssetStatus.READY
            assert exists(root, asset.storage_key)
        for item in result.removed:
            asset = await s.get(Asset, uuid.UUID(item.asset_id or ""))
            assert asset is not None and asset.status is AssetStatus.DELETED
            assert asset.meta["removed_by"] == "sweep:failed_run_audio"
            assert not exists(root, item.path)
    assert result.removed and not result.skipped


async def test_old_gpu_spool_folders_are_reported_and_removed_only_on_apply(
    providers: Providers, tmp_path: Path
) -> None:
    import os
    import time

    spool = tmp_path.parent / f"{tmp_path.name}-gpu-spool"  # outside the storage folder
    for name, age_h in (("oldjob", 30), ("newjob", 1)):
        write(spool, f"{name}/take.flac", b"x" * 100)
        then = time.time() - age_h * 3600
        os.utime(spool / name / "take.flac", (then, then))
        os.utime(spool / name, (then, then))
    items = await sweep.find(get_sessionmaker(), root_of(providers), spool)
    assert [(i.category, i.path, i.size_bytes) for i in items] == [("gpu_spool", "oldjob", 100)]
    assert (spool / "oldjob").is_dir()  # find deleted nothing
    forged = sweep.SweepItem("gpu_spool", "../escape", 1, "forged")
    result = await sweep.apply(get_sessionmaker(), root_of(providers), [*items, forged], spool)
    assert [i.path for i in result.removed] == ["oldjob"]
    assert "outside the storage folder" in dict((i.path, w) for i, w in result.skipped)["../escape"]
    assert not (spool / "oldjob").exists() and (spool / "newjob").is_dir()


async def test_studio_previews_go_with_their_original_never_alone(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    """D-130, review S5: a live asset's preview and peaks aren't orphans; an orphan's are."""
    from omu.studio.preview import PEAKS_SUFFIX, PREVIEW_SUFFIX

    root = root_of(providers)
    await song(client, auth, run_job)
    async with get_sessionmaker()() as s:
        live = (await s.scalars(select(Asset.storage_key).limit(1))).one()
    for suffix in (PREVIEW_SUFFIX, PEAKS_SUFFIX):
        write(root, live + suffix)
        write(root, "ws/x/master/gone.flac" + suffix)
    paths = {i.path for i in await sweep.find(get_sessionmaker(), root)}
    assert not {live + PREVIEW_SUFFIX, live + PEAKS_SUFFIX} & paths
    assert {
        "ws/x/master/gone.flac" + PREVIEW_SUFFIX,
        "ws/x/master/gone.flac" + PEAKS_SUFFIX,
    } <= paths
