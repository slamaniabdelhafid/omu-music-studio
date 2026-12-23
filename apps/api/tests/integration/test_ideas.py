"""Hum ideas and voice takes end to end on mock providers (D-093, D-094): upload, link to the
song (a take to a version, the latest by default), the worker's analysis, the results through
the API, and tenancy."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update

from omu.db.models import Asset, MelodyIdea, Song, SongTrack, SongVersion
from omu.db.session import get_sessionmaker
from omu.providers.registry import Providers
from omu.services import ideas
from omu.testaudio import Note, Section, SongSpec, render_hum, render_song, wav_bytes
from tests.integration.conftest import RecordingQueue, saas_only
from tests.integration.test_library import _put, _start

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]
SR = 22050
HUM = [Note(m, 0.1 + i * 0.5, 0.4) for i, m in enumerate([60, 62, 64, 67, 64])]
GUIDE = SongSpec(100, "G", "major", [Section("verse", 8, [1, 5, 6, 4], 0.8)])


async def upload(
    client: AsyncClient, auth: Auth, kind: str, data: bytes, who: str = "user_u"
) -> str:
    started = await _start(client, auth, who, kind=kind, size_bytes=len(data))
    assert await _put(client, started, data) == 204
    r = await client.post(f"/v1/uploads/{started['asset']['id']}/complete", headers=auth(who))
    assert r.status_code == 200, r.text
    return str(r.json()["id"])


async def song(client: AsyncClient, auth: Auth, run_job: Any, who: str = "user_u") -> str:
    r = await client.post("/v1/songs", json={"input": {"prompt": "x"}}, headers=auth(who))
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"
    return str(r.json()["song_id"])


async def run_tasks(queue: RecordingQueue, providers: Providers) -> list[str]:
    out = []
    for name, item in queue.tasks:
        async with get_sessionmaker()() as s:
            fn = ideas.analyze_melody if name == ideas.MELODY_TASK else ideas.check_voice_take
            out.append(await fn(s, providers.storage, item))
    queue.tasks.clear()
    return out


async def test_a_hum_becomes_notes_with_a_preview(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    asset = await upload(client, auth, "hum_upload", wav_bytes(render_hum(HUM, SR), SR))
    r = await client.post(
        f"/v1/songs/{sid}/melody-ideas", json={"asset_id": asset}, headers=auth("user_u")
    )
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert [t[0] for t in queue.tasks] == ["analyze_melody"]
    assert await run_tasks(queue, providers) == ["ready"]

    [idea] = (await client.get(f"/v1/songs/{sid}/melody-ideas", headers=auth("user_u"))).json()
    assert [n["name"] for n in idea["notes"]] == ["C4", "D4", "E4", "G4", "E4"]
    # C-D-E-G-E fits C major and E minor alike (the same notes): the hint is only a hint.
    assert idea["key_hint"] in {"C major", "E minor"}
    assert idea["audio_url"] and idea["preview_url"]
    preview = await client.get(idea["preview_url"].replace("http://test", ""))
    assert preview.status_code == 200 and preview.content[:4] == b"RIFF"


async def test_a_voice_take_is_checked_against_its_versions_guide(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    # The mock master is a 0.25 s placeholder: give version 1 a real guide to sing over.
    async with get_sessionmaker()() as s:
        v1 = await s.scalar(
            select(SongVersion).join(Song, Song.current_version_id == SongVersion.id)
        )
        assert v1 is not None
        master = await s.get(Asset, v1.master_asset_id)
        assert master is not None
        await providers.storage.put(
            master.storage_key, wav_bytes(render_song(GUIDE, SR), SR), "audio/wav"
        )
    beat = 60 / GUIDE.bpm
    line = [
        Note(67 if i % 2 else 71, i * beat + 0.12, 0.4)
        for i in range(int(GUIDE.duration_s / beat) - 1)
    ]
    take_asset = await upload(client, auth, "voice_take", wav_bytes(render_hum(line, SR), SR))

    r = await client.post(
        f"/v1/songs/{sid}/voice-takes", json={"asset_id": take_asset}, headers=auth("user_u")
    )
    assert r.status_code == 202, r.text
    assert r.json()["version_id"] == str(v1.id)  # the latest version by default (D-090)
    assert await run_tasks(queue, providers) == ["ready"]
    [take] = (await client.get(f"/v1/songs/{sid}/voice-takes", headers=auth("user_u"))).json()
    assert abs(take["check"]["offset_ms"] - 120) <= 10
    assert take["check"]["notes"][0] == "Starts 120 ms late."

    # Filtered by version; a version of another song is not found.
    other = await song(client, auth, run_job)
    other_version = (await client.get(f"/v1/songs/{other}", headers=auth("user_u"))).json()[
        "current_version_id"
    ]
    listed = await client.get(
        f"/v1/songs/{sid}/voice-takes?version_id={v1.id}", headers=auth("user_u")
    )
    assert len(listed.json()) == 1
    bad = await client.post(
        f"/v1/songs/{sid}/voice-takes",
        json={"asset_id": take_asset, "version_id": other_version},
        headers=auth("user_u"),
    )
    assert bad.status_code == 404


async def test_the_upload_kind_is_checked(client: AsyncClient, auth: Auth, run_job: Any) -> None:
    sid = await song(client, auth, run_job)
    hum = await upload(client, auth, "hum_upload", wav_bytes(render_hum(HUM, SR), SR))
    wrong = await client.post(
        f"/v1/songs/{sid}/voice-takes", json={"asset_id": hum}, headers=auth("user_u")
    )
    assert wrong.status_code == 422 and "not a voice_take" in wrong.text


@saas_only
async def test_another_workspace_sees_nothing(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    hum = await upload(client, auth, "hum_upload", wav_bytes(render_hum(HUM, SR), SR))
    stranger = await client.post(
        f"/v1/songs/{sid}/melody-ideas", json={"asset_id": hum}, headers=auth("user_b")
    )
    assert stranger.status_code == 404
    listed = await client.get(f"/v1/songs/{sid}/voice-takes", headers=auth("user_b"))
    assert listed.status_code == 404


# --- delete (D-098)


async def _idea(
    client: AsyncClient, auth: Auth, sid: str, queue: RecordingQueue, providers: Providers
) -> dict[str, Any]:
    asset = await upload(client, auth, "hum_upload", wav_bytes(render_hum(HUM, SR), SR))
    await client.post(
        f"/v1/songs/{sid}/melody-ideas", json={"asset_id": asset}, headers=auth("user_u")
    )
    await run_tasks(queue, providers)
    [idea] = (await client.get(f"/v1/songs/{sid}/melody-ideas", headers=auth("user_u"))).json()
    return dict(idea)


async def _keys(*asset_ids: str) -> list[str]:
    async with get_sessionmaker()() as s:
        rows = await s.execute(
            select(Asset.storage_key).where(Asset.id.in_([uuid.UUID(a) for a in asset_ids]))
        )
        return [r[0] for r in rows]


async def test_deleting_an_idea_removes_its_row_then_its_files(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    idea = await _idea(client, auth, sid, queue, providers)
    async with get_sessionmaker()() as s:
        row = await s.get(MelodyIdea, uuid.UUID(idea["id"]))
        assert row is not None and row.preview_asset_id is not None
        asset_ids = [str(row.asset_id), str(row.preview_asset_id)]
    keys = await _keys(*asset_ids)
    assert len(keys) == 2 and all([await providers.storage.exists(k) for k in keys])

    r = await client.delete(f"/v1/songs/{sid}/melody-ideas/{idea['id']}", headers=auth("user_u"))
    assert r.status_code == 204
    assert (await client.get(f"/v1/songs/{sid}/melody-ideas", headers=auth("user_u"))).json() == []
    assert await _keys(*asset_ids) == []
    assert not any([await providers.storage.exists(k) for k in keys])
    again = await client.delete(
        f"/v1/songs/{sid}/melody-ideas/{idea['id']}", headers=auth("user_u")
    )
    assert again.status_code == 404


async def test_a_take_in_use_is_not_deleted_and_a_free_one_is(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    asset = await upload(client, auth, "voice_take", wav_bytes(render_hum(HUM, SR), SR))
    take = (
        await client.post(
            f"/v1/songs/{sid}/voice-takes", json={"asset_id": asset}, headers=auth("user_u")
        )
    ).json()
    [key] = await _keys(asset)
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            SongTrack(
                workspace_id=(await s.get(Song, uuid.UUID(sid))).workspace_id,  # type: ignore[union-attr]
                song_version_id=uuid.UUID(take["version_id"]),
                role="vocal_user",
                asset_id=uuid.UUID(asset),
            )
        )
    refused = await client.delete(
        f"/v1/songs/{sid}/voice-takes/{take['id']}", headers=auth("user_u")
    )
    assert refused.status_code == 409 and "still used by a track" in refused.text
    assert await providers.storage.exists(key) and await _keys(asset) == [key]

    async with get_sessionmaker()() as s, s.begin():
        await s.execute(update(SongTrack).values(archived_at=func.now()))
    done = await client.delete(f"/v1/songs/{sid}/voice-takes/{take['id']}", headers=auth("user_u"))
    assert done.status_code == 204
    assert (await client.get(f"/v1/songs/{sid}/voice-takes", headers=auth("user_u"))).json() == []
    assert await _keys(asset) == [] and not await providers.storage.exists(key)


async def test_a_file_that_fails_to_delete_leaves_no_row_behind(
    client: AsyncClient,
    auth: Auth,
    run_job: Any,
    queue: RecordingQueue,
    providers: Providers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows go first, so a storage failure leaves an orphan file (which the sweep reports),
    never a row pointing at a missing file."""
    sid = await song(client, auth, run_job)
    idea = await _idea(client, auth, sid, queue, providers)

    async def broken(_key: str) -> None:
        raise OSError("disk busy")

    monkeypatch.setattr(providers.storage, "delete", broken)
    r = await client.delete(f"/v1/songs/{sid}/melody-ideas/{idea['id']}", headers=auth("user_u"))
    assert r.status_code == 204
    async with get_sessionmaker()() as s:
        assert await s.get(MelodyIdea, uuid.UUID(idea["id"])) is None


@saas_only
async def test_another_workspace_cannot_delete(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    idea = await _idea(client, auth, sid, queue, providers)
    r = await client.delete(f"/v1/songs/{sid}/melody-ideas/{idea['id']}", headers=auth("user_b"))
    assert r.status_code == 404
    assert (
        len((await client.get(f"/v1/songs/{sid}/melody-ideas", headers=auth("user_u"))).json()) == 1
    )
