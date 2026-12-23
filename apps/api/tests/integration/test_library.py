"""Uploads (signed direct upload → verify → ready) and projects."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from omu.db.models import Asset
from omu.db.session import get_sessionmaker
from omu.providers.audio_utils import synth_wav
from tests.integration.conftest import saas_only

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]
WAV = synth_wav(7, 0.3)


def _rel(url: str) -> str:
    u = urlparse(url)
    return f"{u.path}?{u.query}"


async def _start(
    client: AsyncClient, auth: Auth, who: str = "user_u", **over: Any
) -> dict[str, Any]:
    body = {
        "kind": "reference_upload",
        "filename": "my ref.wav",
        "content_type": "audio/wav",
        "size_bytes": len(WAV),
    } | over
    r = await client.post("/v1/uploads", json=body, headers=auth(who))
    assert r.status_code == 201, r.text
    return dict(r.json())


async def _put(
    client: AsyncClient, started: dict[str, Any], data: bytes, ct: str | None = None
) -> int:
    up = started["upload"]
    headers = {"Content-Type": ct or up["headers"]["Content-Type"]}
    return (await client.put(_rel(up["url"]), content=data, headers=headers)).status_code


async def _upload(client: AsyncClient, auth: Auth, who: str = "user_u", data: bytes = WAV) -> str:
    started = await _start(client, auth, who, size_bytes=len(data))
    assert await _put(client, started, data) == 204
    r = await client.post(f"/v1/uploads/{started['asset']['id']}/complete", headers=auth(who))
    assert r.status_code == 200, r.text
    return str(r.json()["id"])


# --- Uploads ------------------------------------------------------------------------------


async def test_upload_lifecycle_and_use_as_reference(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    started = await _start(client, auth)
    assert started["asset"]["status"] == "pending_upload"
    assert started["upload"]["method"] == "PUT"
    assert await _put(client, started, WAV) == 204

    asset_id = started["asset"]["id"]
    done = (await client.post(f"/v1/uploads/{asset_id}/complete", headers=auth("user_u"))).json()
    assert done["status"] == "ready" and done["content_type"] == "audio/wav"
    assert done["duration_s"] == pytest.approx(0.3, abs=0.01)
    again = await client.post(f"/v1/uploads/{asset_id}/complete", headers=auth("user_u"))
    assert again.status_code == 200  # idempotent

    listed = (await client.get("/v1/uploads?kind=reference_upload", headers=auth("user_u"))).json()
    assert [a["id"] for a in listed] == [asset_id]

    body = {"input": {"prompt": "like my reference", "reference_asset_ids": [asset_id]}}
    r = await client.post("/v1/songs", json=body, headers=auth("user_u"))
    assert r.status_code == 202, r.text
    gen_id = r.json()["generation"]["id"]
    assert (await run_job(uuid.UUID(gen_id))).value == "succeeded"
    detail = (await client.get(f"/v1/generations/{gen_id}", headers=auth("user_u"))).json()
    ref = next(s for s in detail["stages"] if s["stage"] == "reference_analysis")
    assert ref["status"] == "succeeded"
    assert ref["output"]["references"][0]["asset_id"] == asset_id


async def test_non_audio_disguised_as_wav_is_rejected_and_deleted(
    client: AsyncClient, auth: Auth, providers: Any
) -> None:
    fake = b"<html><script>alert(1)</script></html>"
    started = await _start(client, auth, size_bytes=len(fake))
    assert await _put(client, started, fake) == 204
    r = await client.post(f"/v1/uploads/{started['asset']['id']}/complete", headers=auth("user_u"))
    assert r.status_code == 422 and "not a supported audio format" in r.text
    async with get_sessionmaker()() as s:
        asset = await s.get(Asset, uuid.UUID(started["asset"]["id"]))
        assert asset is not None and asset.status.value == "deleted"
        assert not await providers.storage.exists(asset.storage_key)


async def test_upload_limits_and_type_checks(client: AsyncClient, auth: Auth) -> None:
    for over in (
        {"size_bytes": 51 * 1024 * 1024},
        {"content_type": "image/png"},
        {"kind": "candidate_audio"},
        {"kind": "master"},
    ):
        body = {
            "kind": "reference_upload",
            "filename": "x.wav",
            "content_type": "audio/wav",
            "size_bytes": 10,
        } | over
        r = await client.post("/v1/uploads", json=body, headers=auth("user_u"))
        assert r.status_code == 422, over

    # The signed upload enforces its byte cap even if the client lies about size up front.
    started = await _start(client, auth, kind="sample_upload", size_bytes=10)
    too_big = b"\0" * (25 * 1024 * 1024 + 1)
    assert await _put(client, started, too_big) == 413


async def test_upload_signatures_are_enforced(client: AsyncClient, auth: Auth) -> None:
    started = await _start(client, auth)
    url = started["upload"]["url"]
    assert (
        await client.put(
            _rel(url)[:-4] + "0000", content=WAV, headers={"Content-Type": "audio/wav"}
        )
    ).status_code == 403
    assert await _put(client, started, WAV, ct="audio/mpeg") == 400

    # A download link for some object can't be replayed as an upload link.
    key = urlparse(url).path.removeprefix("/files/")
    from omu.providers.storage import LocalFileStorage

    assert isinstance(client._transport.app.state.providers.storage, LocalFileStorage)  # type: ignore[attr-defined]
    dl = client._transport.app.state.providers.storage.signed_download_url(key)  # type: ignore[attr-defined]
    u = urlparse(dl)
    q = dict(p.split("=", 1) for p in u.query.split("&"))
    forged = f"{u.path}?exp={q['exp']}&max=999999999&ct=audio/wav&sig={q['sig']}"
    assert (
        await client.put(forged, content=WAV, headers={"Content-Type": "audio/wav"})
    ).status_code == 403


async def test_complete_before_upload_and_pending_cap(client: AsyncClient, auth: Auth) -> None:
    started = await _start(client, auth)
    r = await client.post(f"/v1/uploads/{started['asset']['id']}/complete", headers=auth("user_u"))
    assert r.status_code == 422 and "no file" in r.text
    for _ in range(19):
        await _start(client, auth)
    r = await client.post(
        "/v1/uploads",
        json={
            "kind": "reference_upload",
            "filename": "x.wav",
            "content_type": "audio/wav",
            "size_bytes": 10,
        },
        headers=auth("user_u"),
    )
    assert r.status_code == 422 and "unfinished uploads" in r.text


async def test_filename_never_reaches_storage_key(client: AsyncClient, auth: Auth) -> None:
    started = await _start(client, auth, filename="../../etc/passwd\x00\x1b[31m.wav")
    assert started["asset"]["original_filename"] == "passwd[31m.wav"
    async with get_sessionmaker()() as s:
        key = await s.scalar(
            select(Asset.storage_key).where(Asset.id == uuid.UUID(started["asset"]["id"]))
        )
    assert key is not None and "passwd" not in key and ".." not in key


@saas_only
async def test_uploads_are_workspace_scoped(client: AsyncClient, auth: Auth) -> None:
    asset_id = await _upload(client, auth, "user_u")
    assert (await client.get("/v1/uploads", headers=auth("user_v"))).json() == []
    assert (
        await client.post(f"/v1/uploads/{asset_id}/complete", headers=auth("user_v"))
    ).status_code == 404
    assert (
        await client.delete(f"/v1/uploads/{asset_id}", headers=auth("user_v"))
    ).status_code == 404
    body = {"input": {"prompt": "steal", "reference_asset_ids": [asset_id]}}
    assert (await client.post("/v1/songs", json=body, headers=auth("user_v"))).status_code == 422


async def test_deleted_upload_cannot_be_used(client: AsyncClient, auth: Auth) -> None:
    asset_id = await _upload(client, auth)
    assert (
        await client.delete(f"/v1/uploads/{asset_id}", headers=auth("user_u"))
    ).status_code == 204
    body = {"input": {"prompt": "x", "reference_asset_ids": [asset_id]}}
    assert (await client.post("/v1/songs", json=body, headers=auth("user_u"))).status_code == 422
    assert (await client.get("/v1/uploads", headers=auth("user_u"))).json() == []


async def test_upload_kind_must_match_its_use(client: AsyncClient, auth: Auth) -> None:
    started = await _start(client, auth, kind="voice_clip")
    assert await _put(client, started, WAV) == 204
    await client.post(f"/v1/uploads/{started['asset']['id']}/complete", headers=auth("user_u"))
    body = {"input": {"prompt": "x", "sample_asset_id": started["asset"]["id"]}}
    assert (await client.post("/v1/songs", json=body, headers=auth("user_u"))).status_code == 422


# --- Projects -----------------------------------------------------------------------------


async def test_projects_crud_and_song_filing(client: AsyncClient, auth: Auth) -> None:
    h = auth("user_p")
    project = (
        await client.post("/v1/projects", json={"name": "  Night Drives "}, headers=h)
    ).json()
    assert project["name"] == "Night Drives"

    in_project = await client.post(
        "/v1/songs", json={"project_id": project["id"], "input": {"prompt": "a"}}, headers=h
    )
    loose = await client.post("/v1/songs", json={"input": {"prompt": "b"}}, headers=h)
    loose_id = loose.json()["song_id"]
    moved = await client.patch(
        f"/v1/songs/{loose_id}", json={"project_id": project["id"], "title": "B-side"}, headers=h
    )
    assert moved.status_code == 200 and moved.json()["title"] == "B-side"

    detail = (await client.get(f"/v1/projects/{project['id']}", headers=h)).json()
    assert {s["id"] for s in detail["songs"]} == {in_project.json()["song_id"], loose_id}

    unfiled = await client.patch(f"/v1/songs/{loose_id}", json={"project_id": None}, headers=h)
    assert unfiled.json()["project_id"] is None

    archived = await client.patch(
        f"/v1/projects/{project['id']}", json={"archived": True}, headers=h
    )
    assert archived.json()["archived_at"] is not None
    assert (await client.get("/v1/projects", headers=h)).json() == []
    assert len((await client.get("/v1/projects?include_archived=true", headers=h)).json()) == 1

    assert (await client.delete(f"/v1/projects/{project['id']}", headers=h)).status_code == 204
    song = (await client.get(f"/v1/songs/{in_project.json()['song_id']}", headers=h)).json()
    assert song["project_id"] is None  # songs survive project deletion


@saas_only
async def test_projects_are_workspace_scoped(client: AsyncClient, auth: Auth) -> None:
    mine = (await client.post("/v1/projects", json={"name": "mine"}, headers=auth("user_p"))).json()
    other = auth("user_q")
    assert (await client.get(f"/v1/projects/{mine['id']}", headers=other)).status_code == 404
    assert (
        await client.patch(f"/v1/projects/{mine['id']}", json={"name": "x"}, headers=other)
    ).status_code == 404
    assert (await client.delete(f"/v1/projects/{mine['id']}", headers=other)).status_code == 404
    r = await client.post(
        "/v1/songs", json={"project_id": mine["id"], "input": {"prompt": "x"}}, headers=other
    )
    assert r.status_code == 404
    theirs = (await client.post("/v1/songs", json={"input": {"prompt": "y"}}, headers=other)).json()
    r = await client.patch(
        f"/v1/songs/{theirs['song_id']}", json={"project_id": mine["id"]}, headers=other
    )
    assert r.status_code == 404
    r = await client.patch(
        f"/v1/songs/{theirs['song_id']}", json={"title": "z"}, headers=auth("user_p")
    )
    assert r.status_code == 404
