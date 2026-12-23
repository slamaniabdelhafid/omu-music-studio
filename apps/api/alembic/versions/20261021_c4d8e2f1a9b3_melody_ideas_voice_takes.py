"""melody_ideas and voice_takes (OMU_CHANGES §7a, §8; D-093, D-094)

Revision ID: c4d8e2f1a9b3
Revises: 9b2e5c1d7a40
Create Date: 2026-10-21 16:00:00

"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4d8e2f1a9b3"
down_revision: str | Sequence[str] | None = "9b2e5c1d7a40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _common(table: str) -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("song_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f(f"fk_{table}_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["song_id"], ["songs.id"], name=op.f(f"fk_{table}_song_id_songs"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f(f"fk_{table}_asset_id_assets"),
            ondelete="CASCADE",
        ),
    ]


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "melody_ideas",
        *_common("melody_ideas"),
        sa.Column("notes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("key_hint", sa.String(length=16), nullable=True),
        sa.Column("preview_asset_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["preview_asset_id"],
            ["assets.id"],
            name=op.f("fk_melody_ideas_preview_asset_id_assets"),
            ondelete="SET NULL",
        ),
    )
    op.create_index(op.f("ix_melody_ideas_workspace_id"), "melody_ideas", ["workspace_id"])
    op.create_index(op.f("ix_melody_ideas_song_id"), "melody_ideas", ["song_id"])
    op.create_table(
        "voice_takes",
        *_common("voice_takes"),
        sa.Column("song_version_id", sa.Uuid(), nullable=False),
        sa.Column("check", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["song_version_id"],
            ["song_versions.id"],
            name=op.f("fk_voice_takes_song_version_id_song_versions"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(op.f("ix_voice_takes_workspace_id"), "voice_takes", ["workspace_id"])
    op.create_index(op.f("ix_voice_takes_song_id"), "voice_takes", ["song_id"])
    op.create_index(op.f("ix_voice_takes_song_version_id"), "voice_takes", ["song_version_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_voice_takes_song_version_id"), table_name="voice_takes")
    op.drop_index(op.f("ix_voice_takes_song_id"), table_name="voice_takes")
    op.drop_index(op.f("ix_voice_takes_workspace_id"), table_name="voice_takes")
    op.drop_table("voice_takes")
    op.drop_index(op.f("ix_melody_ideas_song_id"), table_name="melody_ideas")
    op.drop_index(op.f("ix_melody_ideas_workspace_id"), table_name="melody_ideas")
    op.drop_table("melody_ideas")
