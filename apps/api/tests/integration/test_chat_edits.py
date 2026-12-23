"""Chat edits through the API on mock providers (D-077, D-078): mix edits applied and undone,
creative edits only proposed, one question for an unclear message, snapshots, tenancy."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from omu.db.models import Asset, Song, SongMessage, SongVersion
from omu.db.session import get_sessionmaker
from tests.integration.conftest import RecordingQueue, saas_only

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]
BODY = {"input": {"prompt": "Rainy neon drive", "target_duration_s": 60}}


async def song(client: AsyncClient, auth: Auth, run_job: Any, user: str = "user_a") -> str:
    r = await client.post("/v1/songs", json=BODY, headers=auth(user))
    assert (await run_job(uuid.UUID(r.json()["generation"]["id"]))).value == "succeeded"
    return str(r.json()["song_id"])


async def say(client: AsyncClient, auth: Auth, song_id: str, text: str) -> Any:
    return await client.post(
        f"/v1/songs/{song_id}/chat", json={"message": text}, headers=auth("user_a")
    )


async def master_lasts(song_id: str, seconds: float) -> None:
    """The mock master is a 2-second placeholder; give it a real song's length."""
    async with get_sessionmaker()() as s, s.begin():
        version = await s.scalar(
            select(SongVersion)
            .join(Song, Song.current_version_id == SongVersion.id)
            .where(Song.id == uuid.UUID(song_id))
        )
        assert version is not None and version.master_asset_id is not None
        await s.execute(
            update(Asset).where(Asset.id == version.master_asset_id).values(duration_s=seconds)
        )


async def test_a_range_past_the_real_master_is_refused(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    """The song's length is the master's real duration (here the mock's 2 s), not the plan's."""
    sid = await song(client, auth, run_job)
    body = (await say(client, auth, sid, "more reverb from 0:10 to 0:20")).json()
    assert body["kind"] == "clarify" and "past the end of the song (" in body["reply"]


async def test_a_mix_edit_is_applied_stored_and_undoable(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    await master_lasts(sid, 60.0)
    r = await say(client, auth, sid, "more reverb from 0:10 to 0:20")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "mix_edit" and len(body["applied"]) == 1
    assert body["applied"][0]["range"] == {"start_s": 10.0, "end_s": 20.0}
    assert body["edits"]["can_undo"] and not body["edits"]["can_redo"]
    assert body["edits"]["effective"]["mix"]["chain"][0]["effect"] == "reverb"

    async with get_sessionmaker()() as s:
        reply = await s.get(SongMessage, uuid.UUID(body["reply_message_id"]))
        asked = await s.get(SongMessage, uuid.UUID(body["user_message_id"]))
    assert reply is not None and asked is not None
    assert reply.kind == "mix_edit" and reply.seq > asked.seq
    assert reply.edit_batch is not None and len(reply.edit_batch["ops"]) == 1
    assert body["edits"]["batches"][0]["message_id"] == str(asked.id)  # ops link to the message

    undone = await client.post(f"/v1/songs/{sid}/edits/undo", headers=auth("user_a"))
    assert undone.status_code == 200 and undone.json()["effective"] == {}
    again = await client.post(f"/v1/songs/{sid}/edits/undo", headers=auth("user_a"))
    assert again.status_code == 409
    redone = await client.post(f"/v1/songs/{sid}/edits/redo", headers=auth("user_a"))
    assert redone.json()["effective"]["mix"]["chain"][0]["effect"] == "reverb"
    got = await client.get(f"/v1/songs/{sid}/edits", headers=auth("user_a"))
    assert got.json() == redone.json()


async def test_a_creative_edit_is_proposed_and_nothing_is_queued(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue
) -> None:
    sid = await song(client, auth, run_job)
    queued = len(queue.enqueued)
    body = (await say(client, auth, sid, "change the mood to darker")).json()
    assert body["kind"] == "creative_edit" and body["applied"] == []
    assert body["regeneration"]["entry_stage"] == "direction"
    assert body["regeneration"]["needs_gpu"] is True
    assert len(queue.enqueued) == queued  # confirmed separately through /regenerate


async def test_an_unclear_message_gets_a_question_and_changes_nothing(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    body = (await say(client, auth, sid, "enhance quality")).json()
    assert body["kind"] == "clarify" and body["question"] and body["applied"] == []
    assert body["edits"]["batches"] == []
    # Without stems a vocal edit can't be applied: it asks, and says why.
    body = (await say(client, auth, sid, "make the vocal warmer")).json()
    assert body["kind"] == "clarify" and "no vocal_guide track" in body["reply"]


async def test_snapshots_restore_and_keep_what_they_replace(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    await say(client, auth, sid, "make it louder")
    snap = await client.post(
        f"/v1/songs/{sid}/snapshots", json={"name": "louder"}, headers=auth("user_a")
    )
    assert snap.status_code == 201 and snap.json()["ops"] == 1
    await say(client, auth, sid, "make it quieter")
    await say(client, auth, sid, "more reverb")
    r = await client.post(
        f"/v1/songs/{sid}/snapshots/{snap.json()['id']}/restore", headers=auth("user_a")
    )
    assert r.status_code == 200
    assert (
        r.json()["effective"]["mix"]["gain_db"] == 3.0
        and r.json()["effective"]["mix"]["chain"] == []
    )
    names = [
        x["name"]
        for x in (await client.get(f"/v1/songs/{sid}/snapshots", headers=auth("user_a"))).json()
    ]
    assert names == ["louder", "before restoring louder"]
    missing = await client.post(
        f"/v1/songs/{sid}/snapshots/{uuid.uuid4()}/restore", headers=auth("user_a")
    )
    assert missing.status_code == 404


async def test_bad_input_and_a_song_without_a_version(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    assert (await say(client, auth, sid, "")).status_code == 422
    assert (await say(client, auth, sid, "x" * 2001)).status_code == 422
    assert (await say(client, auth, str(uuid.uuid4()), "louder")).status_code == 404
    draft = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))  # not run yet
    r = await say(client, auth, draft.json()["song_id"], "louder")
    assert r.status_code == 409 and "no finished version" in r.json()["detail"]


@saas_only
async def test_another_workspace_sees_nothing(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    await say(client, auth, sid, "make it louder")
    other = auth("user_b")
    for method, path, body in [
        ("post", f"/v1/songs/{sid}/chat", {"message": "make it quieter"}),
        ("get", f"/v1/songs/{sid}/edits", None),
        ("post", f"/v1/songs/{sid}/edits/undo", None),
        ("post", f"/v1/songs/{sid}/edits/redo", None),
        ("post", f"/v1/songs/{sid}/snapshots", {"name": "mine"}),
        ("get", f"/v1/songs/{sid}/snapshots", None),
    ]:
        kwargs: dict[str, Any] = {"headers": other} | ({"json": body} if body else {})
        r = await getattr(client, method)(path, **kwargs)
        assert r.status_code == 404, (path, r.status_code)
    async with get_sessionmaker()() as s:
        texts = list(await s.scalars(select(SongMessage.content)))
    assert "make it quieter" not in texts  # the refused message wasn't stored
