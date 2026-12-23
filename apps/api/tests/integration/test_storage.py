"""Local storage (D-053): FLAC + MP3 previews, durations, the overview, the two-step cleanup of
unchosen takes, and the free-disk guard. Everything runs on a temporary folder and omu_test."""

from __future__ import annotations

import hashlib
import io
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np
import pytest
import soundfile as sf
from httpx import AsyncClient
from sqlalchemy import select

from omu.audio_formats import sniff_audio
from omu.db.models import Asset, Candidate
from omu.db.models.enums import AssetKind, AssetStatus
from omu.db.session import get_sessionmaker
from omu.providers.registry import Providers
from tests.integration.conftest import saas_only

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]
BODY = {
    "input": {"prompt": "Rainy neon drive", "lyrics": "Headlights blur", "target_duration_s": 60}
}


def encoded(fmt: str, seconds: float = 1.5) -> bytes:
    t = np.arange(int(44_100 * seconds)) / 44_100
    x = (0.2 * np.sin(2 * np.pi * 330 * t)).astype("float32")
    buf = io.BytesIO()
    subtype = "MPEG_LAYER_III" if fmt == "MP3" else "PCM_16"
    sf.write(buf, np.stack([x, x], 1), 44_100, format=fmt, subtype=subtype)
    return buf.getvalue()


async def make_song(client: AsyncClient, auth: Auth, run_job: Any, who: str = "user_a") -> str:
    r = await client.post("/v1/songs", json=BODY, headers=auth(who))
    assert r.status_code == 202, r.text
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"
    return str(r.json()["song_id"])


async def assets_of(kind: AssetKind | None = None) -> list[Asset]:
    async with get_sessionmaker()() as s:
        q = select(Asset)
        if kind is not None:
            q = q.where(Asset.kind == kind)
        return list(await s.scalars(q))


def files_under(providers: Providers) -> list[Path]:
    root = Path(providers.storage.root)  # type: ignore[attr-defined]
    return [p for p in root.rglob("*") if p.is_file()]


def file_of(providers: Providers, asset: Asset) -> Path:
    return Path(providers.storage.root) / asset.storage_key  # type: ignore[attr-defined]


async def test_generated_audio_is_flac_with_sha256_and_an_mp3_preview(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    await make_song(client, auth, run_job)
    takes = await assets_of(AssetKind.CANDIDATE_AUDIO)
    stems = await assets_of(AssetKind.STEM)
    previews = await assets_of(AssetKind.PREVIEW)
    assert len(takes) == 3 and stems
    for asset in takes + stems + await assets_of(AssetKind.MIX) + await assets_of(AssetKind.MASTER):
        data = file_of(providers, asset).read_bytes()
        assert asset.content_type == "audio/flac" and data[:4] == b"fLaC"
        assert asset.sha256 == hashlib.sha256(data).hexdigest()
        assert asset.size_bytes == len(data) and asset.duration_s and asset.duration_s > 0
    # A preview per take, mix and master; none for stems.
    sources = {p.source_asset_id for p in previews}
    assert {t.id for t in takes} <= sources
    assert not {s.id for s in stems} & sources
    for preview in previews:
        assert sniff_audio(file_of(providers, preview).read_bytes()[:16]) == "audio/mpeg"
    # No temp files are left behind by the atomic writes.
    assert not [p for p in files_under(providers) if p.name.endswith(".tmp")]


@pytest.mark.parametrize(("fmt", "ct"), [("FLAC", "audio/flac"), ("MP3", "audio/mpeg")])
async def test_flac_and_mp3_uploads_get_a_duration(
    client: AsyncClient, auth: Auth, fmt: str, ct: str
) -> None:
    data = encoded(fmt)
    body = {
        "kind": "reference_upload",
        "filename": f"x.{fmt.lower()}",
        "content_type": ct,
        "size_bytes": len(data),
    }
    started = (await client.post("/v1/uploads", json=body, headers=auth("user_u"))).json()
    u = urlparse(started["upload"]["url"])
    put = await client.put(f"{u.path}?{u.query}", content=data, headers={"Content-Type": ct})
    assert put.status_code == 204
    done = await client.post(
        f"/v1/uploads/{started['asset']['id']}/complete", headers=auth("user_u")
    )
    assert done.status_code == 200, done.text
    assert done.json()["content_type"] == ct
    assert done.json()["duration_s"] == pytest.approx(1.5, abs=0.06)  # MP3 adds encoder padding


async def test_storage_overview_matches_the_files(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    song_id = await make_song(client, auth, run_job)
    r = await client.get("/v1/storage", headers=auth("user_a"))
    assert r.status_code == 200, r.text
    o = r.json()
    ready = [a for a in await assets_of() if a.status is AssetStatus.READY]
    assert o["total_bytes"] == sum(file_of(providers, a).stat().st_size for a in ready)
    [song] = o["songs"]
    assert song["song_id"] == song_id and song["total_bytes"] == o["total_bytes"]
    assert set(song["by_group"]) == {"takes", "stems", "mixes", "masters", "previews"}
    assert (
        0 < song["unchosen_take_bytes"] < song["by_group"]["takes"] + song["by_group"]["previews"]
    )
    assert o["free_bytes"] > 0


@saas_only
async def test_storage_and_cleanup_are_workspace_scoped(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    song_id = await make_song(client, auth, run_job, who="user_a")
    other = (await client.get("/v1/storage", headers=auth("user_b"))).json()
    assert other["total_bytes"] == 0 and other["songs"] == []
    r = await client.post(f"/v1/songs/{song_id}/cleanup/preview", headers=auth("user_b"))
    assert r.status_code == 404
    token = (
        await client.post(f"/v1/songs/{song_id}/cleanup/preview", headers=auth("user_a"))
    ).json()["token"]
    r = await client.post(
        f"/v1/songs/{song_id}/cleanup", json={"token": token}, headers=auth("user_b")
    )
    assert r.status_code == 404
    assert all(a.status is AssetStatus.READY for a in await assets_of())


async def test_cleanup_previews_first_then_removes_exactly_that(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    song_id = await make_song(client, auth, run_job)
    before = {a.id: a for a in await assets_of()}

    preview = (
        await client.post(f"/v1/songs/{song_id}/cleanup/preview", headers=auth("user_a"))
    ).json()
    # Two unchosen takes, each with its MP3 preview; nothing deleted by previewing.
    kinds = sorted(f["kind"] for f in preview["files"])
    assert kinds == ["candidate_audio", "candidate_audio", "preview", "preview"]
    assert preview["total_bytes"] == sum(f["size_bytes"] for f in preview["files"])
    assert all(a.status is AssetStatus.READY for a in await assets_of())
    assert all(file_of(providers, a).exists() for a in before.values())

    r = await client.post(
        f"/v1/songs/{song_id}/cleanup", json={"token": preview["token"]}, headers=auth("user_a")
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"removed_files": 4, "freed_bytes": preview["total_bytes"]}
    removed = {uuid.UUID(f["asset_id"]) for f in preview["files"]}
    for asset in await assets_of():
        gone = asset.id in removed
        assert (asset.status is AssetStatus.DELETED) is gone
        assert file_of(providers, before[asset.id]).exists() is not gone

    # The chosen take still plays; the removed ones say so instead of a link.
    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_a"))).json()
    version = song["versions"][0]
    detail = (
        await client.get(f"/v1/songs/{song_id}/versions/{version['id']}", headers=auth("user_a"))
    ).json()
    playing = [t for t in detail["takes"] if t["audio_url"]]
    assert len(playing) == 1 and playing[0]["id"] == version["selected_candidate_id"]
    assert sum(t["audio_removed"] for t in detail["takes"]) == 2

    # A take switch to a removed take is refused before any run starts.
    async with get_sessionmaker()() as s:
        removed_take = await s.scalar(
            select(Candidate).where(Candidate.audio_asset_id.in_(removed))
        )
    assert removed_take is not None
    r = await client.post(
        f"/v1/songs/{song_id}/regenerate",
        json={"preferred_candidate_index": removed_take.index},
        headers=auth("user_a"),
    )
    assert r.status_code == 422 and "removed in a storage cleanup" in r.text


async def test_a_stale_or_forged_cleanup_token_is_refused(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    song_id = await make_song(client, auth, run_job)
    token = (
        await client.post(f"/v1/songs/{song_id}/cleanup/preview", headers=auth("user_a"))
    ).json()["token"]
    exp, _, mac = token.partition(".")
    for bad in (f"{int(exp) + 1}.{mac}", f"{exp}.{'0' * 64}", f"1.{mac}"):
        r = await client.post(
            f"/v1/songs/{song_id}/cleanup", json={"token": bad}, headers=auth("user_a")
        )
        assert r.status_code == 409, bad
    # A second song's takes don't change this preview, but a different song's token can't be used.
    other = await make_song(client, auth, run_job)
    r = await client.post(
        f"/v1/songs/{other}/cleanup", json={"token": token}, headers=auth("user_a")
    )
    assert r.status_code == 409
    assert all(a.status is AssetStatus.READY for a in await assets_of())


async def test_uploads_are_refused_when_the_disk_would_get_too_full(
    client: AsyncClient, auth: Auth, providers: Providers
) -> None:
    providers.storage.min_free_bytes = 10**18  # type: ignore[attr-defined]  # "keep 1 EB free"
    data = encoded("FLAC")
    body = {
        "kind": "reference_upload",
        "filename": "x.flac",
        "content_type": "audio/flac",
        "size_bytes": len(data),
    }
    started = (await client.post("/v1/uploads", json=body, headers=auth("user_u"))).json()
    u = urlparse(started["upload"]["url"])
    r = await client.put(
        f"{u.path}?{u.query}", content=data, headers={"Content-Type": "audio/flac"}
    )
    assert r.status_code == 507 and "LOCAL_STORAGE_MIN_FREE_GB" in r.text
    assert files_under(providers) == []


async def test_storing_a_gpu_download_releases_its_spool_copy_only_when_identical(
    providers: Providers, tmp_path: Path
) -> None:
    """Through the real store: a FLAC stem stored byte-for-byte releases its spool copy; a WAV
    take (stored converted to FLAC, so different bytes) keeps it."""
    from omu.db.models import Workspace
    from omu.pipeline.db_store import DbPipelineStore
    from omu.services import spool

    async with get_sessionmaker()() as s, s.begin():
        ws = Workspace(name="spool test")
        s.add(ws)
        await s.flush()
        ws_id = ws.id
    store = DbPipelineStore(
        get_sessionmaker(), providers.storage, generation_id=None, workspace_id=ws_id
    )  # type: ignore[arg-type]
    flac = encoded("FLAC", 1.0)
    stem_copy = tmp_path / "spool" / "job" / "vocals.flac"
    stem_copy.parent.mkdir(parents=True)
    stem_copy.write_bytes(flac)
    spool.register(hashlib.sha256(flac).hexdigest(), stem_copy)
    await store.save_audio(
        kind=AssetKind.STEM, data=flac, content_type="audio/flac", stem_name="vocals"
    )
    assert not stem_copy.exists()

    wav = encoded("WAV", 1.0)
    take_copy = tmp_path / "spool" / "job2" / "take.wav"
    take_copy.parent.mkdir(parents=True)
    take_copy.write_bytes(wav)
    spool.register(hashlib.sha256(wav).hexdigest(), take_copy)
    await store.save_audio(kind=AssetKind.CANDIDATE_AUDIO, data=wav, content_type="audio/wav")
    assert take_copy.exists()  # stored as FLAC: not identical, so the spool copy stays
