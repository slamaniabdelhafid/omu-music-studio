"""Conversation order follows the database sequence, never the clock (D-045)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from omu.db.models import SongMessage
from omu.db.models.enums import MessageRole
from omu.db.session import get_sessionmaker
from tests.integration.test_songs_api import BODY

pytestmark = pytest.mark.integration

Auth = Callable[[str], dict[str, str]]


async def test_messages_order_by_seq_even_when_created_at_disagrees(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    r = await client.post("/v1/songs", json=BODY, headers=auth("user_a"))
    song_id = uuid.UUID(r.json()["song_id"])
    await run_job(uuid.UUID(r.json()["generation"]["id"]))

    # Three more messages, then make the clock lie: created_at runs backwards across all of
    # them, and two of them share an identical timestamp.
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    async with get_sessionmaker()() as s, s.begin():
        for text in ("third", "fourth", "fifth"):
            s.add(SongMessage(song_id=song_id, role=MessageRole.USER, content=text))
    async with get_sessionmaker()() as s, s.begin():
        rows = (
            await s.scalars(
                SongMessage.__table__.select()
                .where(SongMessage.song_id == song_id)
                .order_by(SongMessage.seq)
                .with_only_columns(SongMessage.id)
            )
        ).all()
        stamps = [
            t0 + timedelta(minutes=5),
            t0 + timedelta(minutes=4),
            t0,
            t0,
            t0 - timedelta(days=1),
        ]
        for message_id, stamp in zip(rows, stamps, strict=True):
            await s.execute(
                update(SongMessage).where(SongMessage.id == message_id).values(created_at=stamp)
            )

    song = (await client.get(f"/v1/songs/{song_id}", headers=auth("user_a"))).json()
    messages = song["messages"]
    seqs = [m["seq"] for m in messages]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert [m["role"] for m in messages[:2]] == ["user", "assistant"]
    assert [m["content"] for m in messages[2:]] == ["third", "fourth", "fifth"]
    # The timestamps really do disagree with that order (so the test proves something).
    created = [m["created_at"] for m in messages]
    assert created != sorted(created)
