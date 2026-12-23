"""DB-free schema checks: mappers configure and DDL compiles for PostgreSQL."""

from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable

import omu.db.models  # noqa: F401
from omu.db.base import Base

TENANT_TABLES = {
    "projects",
    "songs",
    "generations",
    "assets",
    "voice_profiles",
    "training_jobs",
    "subscriptions",
    "credit_ledger",
    "song_tracks",
    "mix_states",
    "edit_snapshots",
    "llm_calls",
    "melody_ideas",
    "voice_takes",
}


def test_mappers_configure() -> None:
    configure_mappers()


def test_ddl_compiles_for_postgres() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    for table in Base.metadata.sorted_tables:
        str(CreateTable(table).compile(dialect=dialect))


def test_top_level_tenant_tables_carry_workspace_id() -> None:
    for name in TENANT_TABLES:
        table = Base.metadata.tables[name]
        fks = {fk.target_fullname for fk in table.c.workspace_id.foreign_keys}
        assert fks == {"workspaces.id"}, name
