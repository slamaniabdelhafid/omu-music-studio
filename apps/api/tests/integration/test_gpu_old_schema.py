"""`gpu.py volume` on a database older than the code (D-096): on 2026-10-21 the owner's dev
database was two migrations behind, and the command saved the record, then crashed while
showing spend (it reads `llm_calls`, which didn't exist there yet). Reproduced on a throwaway
database migrated only to that old revision."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from omu.config import get_settings
from omu.services.gpu_control import record_volume
from tests.integration.conftest import isolated_settings
from tests.integration.test_migration_roundtrip import alembic

pytestmark = pytest.mark.integration
OLD = "3fa3ab6721b5"  # the dev database's revision on 2026-10-21, before llm_calls


async def test_recording_a_volume_on_an_old_schema_saves_and_explains() -> None:
    base = get_settings().database_url
    name = f"omu_oldschema_{uuid.uuid4().hex[:8]}"
    url = base.rpartition("/")[0] + f"/{name}"
    admin = base.replace("postgresql+asyncpg", "postgresql").rpartition("/")[0] + "/postgres"
    conn = await asyncpg.connect(admin)
    await conn.execute(f'CREATE DATABASE "{name}"')
    await conn.close()
    engine = create_async_engine(url)
    try:
        alembic(url, "upgrade", OLD)
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            out = await record_volume(
                s,
                isolated_settings(),
                "omu-models",
                size_gb=50,
                data_center="EU-RO-1",
                created=datetime(2026, 10, 18, 19, tzinfo=UTC),
                deleted=datetime(2026, 10, 20, 19, 30, tzinfo=UTC),
                rate=None,
                note=None,
            )
        assert out.code == 0
        assert out.lines[0].startswith("Saved. Spend not shown: the database schema is older")
        dsn = url.replace("postgresql+asyncpg", "postgresql")
        db = await asyncpg.connect(dsn)
        try:
            row = await db.fetchrow("SELECT name, deleted_on FROM gpu_volumes")
        finally:
            await db.close()
        assert row["name"] == "omu-models"
        assert row["deleted_on"] == datetime(2026, 10, 20, 19, 30, tzinfo=UTC)
    finally:
        await engine.dispose()
        conn = await asyncpg.connect(admin)
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.close()
