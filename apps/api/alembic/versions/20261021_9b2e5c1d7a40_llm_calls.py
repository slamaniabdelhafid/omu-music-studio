"""llm_calls: LLM spend outside pipeline runs (chat router, regeneration quote) (D-083)

Revision ID: 9b2e5c1d7a40
Revises: 4604a412a9bf
Create Date: 2026-10-21 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9b2e5c1d7a40"
down_revision: str | Sequence[str] | None = "4604a412a9bf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("song_id", sa.Uuid(), nullable=True),
        sa.Column("task", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=8), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_calls")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_llm_calls_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["song_id"], ["songs.id"], name=op.f("fk_llm_calls_song_id_songs"), ondelete="SET NULL"
        ),
    )
    op.create_index(op.f("ix_llm_calls_workspace_id"), "llm_calls", ["workspace_id"])
    op.create_index(op.f("ix_llm_calls_song_id"), "llm_calls", ["song_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_llm_calls_song_id"), table_name="llm_calls")
    op.drop_index(op.f("ix_llm_calls_workspace_id"), table_name="llm_calls")
    op.drop_table("llm_calls")
