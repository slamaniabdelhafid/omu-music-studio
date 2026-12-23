"""Every migration up, the chat-edit migrations down one at a time, and up again, on a
throwaway database (D-078, D-083).

Runs alembic in a subprocess against a database this test creates and drops (never omu or
omu_test), then checks that each migration's tables and columns come and go."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest

from omu.config import get_settings

pytestmark = pytest.mark.integration
API = Path(__file__).resolve().parents[2]
NEW_TABLES = {"song_tracks", "mix_states", "edit_snapshots"}  # 4604a412a9bf (D-078)
USAGE_TABLES = {"llm_calls"}  # 9b2e5c1d7a40 (D-083)
IDEA_TABLES = {"melody_ideas", "voice_takes"}  # c4d8e2f1a9b3 (D-093, D-094)
STUDIO_TABLES = {"studio_projects", "studio_jobs"}


def alembic(url: str, *args: str) -> str:
    env = os.environ | {"DATABASE_URL": url}
    out = subprocess.run(  # noqa: S603 (a fixed command on a throwaway database)
        [sys.executable, "-m", "alembic", *args],
        cwd=API,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout


async def shape(dsn: str) -> tuple[set[str], set[str]]:
    conn = await asyncpg.connect(dsn)
    try:
        tables = {
            r["tablename"]
            for r in await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public'")
        }
        cols = {
            r["column_name"]
            for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'song_messages'"
            )
        }
    finally:
        await conn.close()
    return tables, cols


VOICE_COLUMNS = {"converter", "settings", "model_asset_id", "target_asset_id"}  # D-162


async def voice_columns(dsn: str) -> set[str]:
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'voice_profiles'"
        )
    finally:
        await conn.close()
    return {r["column_name"] for r in rows}


async def test_upgrade_downgrade_upgrade_on_a_throwaway_database() -> None:
    base = get_settings().database_url  # omu_test's URL; only its server is reused
    name = f"omu_migrate_{uuid.uuid4().hex[:8]}"
    url = base.rpartition("/")[0] + f"/{name}"
    admin = base.replace("postgresql+asyncpg", "postgresql").rpartition("/")[0] + "/postgres"
    dsn = url.replace("postgresql+asyncpg", "postgresql")
    conn = await asyncpg.connect(admin)
    await conn.execute(f'CREATE DATABASE "{name}"')
    await conn.close()
    try:
        alembic(url, "upgrade", "head")
        tables, cols = await shape(dsn)
        assert (NEW_TABLES | USAGE_TABLES | IDEA_TABLES | STUDIO_TABLES) <= tables
        assert VOICE_COLUMNS <= await voice_columns(dsn)
        alembic(url, "downgrade", "-1")  # the voice conversion columns go, the rest stays
        assert not VOICE_COLUMNS & await voice_columns(dsn)
        assert "lora_asset_id" in await voice_columns(dsn)
        tables, cols = await shape(dsn)
        assert STUDIO_TABLES <= tables
        alembic(url, "downgrade", "-1")  # the Studio tables go (D-118), the idea tables stay
        tables, cols = await shape(dsn)
        assert not STUDIO_TABLES & tables and IDEA_TABLES <= tables
        alembic(url, "downgrade", "-1")  # the idea tables go, llm_calls stays
        tables, cols = await shape(dsn)
        assert not IDEA_TABLES & tables and USAGE_TABLES <= tables
        alembic(url, "downgrade", "-1")  # llm_calls goes, the chat-edit tables stay
        tables, cols = await shape(dsn)
        assert not USAGE_TABLES & tables and NEW_TABLES <= tables
        alembic(url, "downgrade", "-1")  # then the chat-edit tables and columns go
        tables, cols = await shape(dsn)
        assert not NEW_TABLES & tables and not {"kind", "edit_batch"} & cols
        assert "gpu_volumes" in tables  # the previous migration's tables stay
        alembic(url, "upgrade", "head")
        tables, cols = await shape(dsn)
        assert (NEW_TABLES | USAGE_TABLES | IDEA_TABLES) <= tables and {
            "kind",
            "edit_batch",
        } <= cols
        assert STUDIO_TABLES <= tables
        assert VOICE_COLUMNS <= await voice_columns(dsn)
        assert "7e3b9d2c4a61" in alembic(url, "current")
    finally:
        conn = await asyncpg.connect(admin)
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}"')  # only the one made above
        await conn.close()
