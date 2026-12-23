"""chat edits: song_tracks, mix_states, edit_snapshots, song_messages kind/edit_batch (D-078)

Revision ID: 4604a412a9bf
Revises: 3fa3ab6721b5
Create Date: 2026-10-21 00:10:00

"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4604a412a9bf"
down_revision: str | Sequence[str] | None = "3fa3ab6721b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column[sa.DateTime]]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def _owned(table: str) -> list[Any]:
    """id, workspace_id and song_version_id with their keys, as every new table has them."""
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("song_version_id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f(f"fk_{table}_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["song_version_id"],
            ["song_versions.id"],
            name=op.f(f"fk_{table}_song_version_id_song_versions"),
            ondelete="CASCADE",
        ),
    ]


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "song_tracks",
        *_owned("song_tracks"),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_song_tracks_asset_id_assets"),
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "song_version_id", "role", name=op.f("uq_song_tracks_song_version_id_role")
        ),
    )
    op.create_index(op.f("ix_song_tracks_workspace_id"), "song_tracks", ["workspace_id"])
    op.create_table(
        "mix_states",
        *_owned("mix_states"),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("edit_list", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.UniqueConstraint("song_version_id", name=op.f("uq_mix_states_song_version_id")),
    )
    op.create_index(op.f("ix_mix_states_workspace_id"), "mix_states", ["workspace_id"])
    op.create_table(
        "edit_snapshots",
        *_owned("edit_snapshots"),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("edit_list", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    )
    op.create_index(op.f("ix_edit_snapshots_workspace_id"), "edit_snapshots", ["workspace_id"])
    op.create_index(
        op.f("ix_edit_snapshots_song_version_id"), "edit_snapshots", ["song_version_id"]
    )
    op.add_column("song_messages", sa.Column("kind", sa.String(length=16), nullable=True))
    op.add_column(
        "song_messages",
        sa.Column("edit_batch", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("song_messages", "edit_batch")
    op.drop_column("song_messages", "kind")
    op.drop_index(op.f("ix_edit_snapshots_song_version_id"), table_name="edit_snapshots")
    op.drop_index(op.f("ix_edit_snapshots_workspace_id"), table_name="edit_snapshots")
    op.drop_table("edit_snapshots")
    op.drop_index(op.f("ix_mix_states_workspace_id"), table_name="mix_states")
    op.drop_table("mix_states")
    op.drop_index(op.f("ix_song_tracks_workspace_id"), table_name="song_tracks")
    op.drop_table("song_tracks")
