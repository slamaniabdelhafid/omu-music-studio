"""studio_projects and studio_jobs (OMU Studio, D-118)

Revision ID: 5d1a7c3e9f20
Revises: c4d8e2f1a9b3
Create Date: 2026-11-12 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "5d1a7c3e9f20"
down_revision: str | Sequence[str] | None = "c4d8e2f1a9b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _stamps() -> list[sa.Column[sa.DateTime]]:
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


def upgrade() -> None:
    op.create_table(
        "studio_projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("song_id", sa.Uuid(), nullable=False),
        sa.Column("source_version_id", sa.Uuid(), nullable=True),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        *_stamps(),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_studio_projects_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["song_id"],
            ["songs.id"],
            name=op.f("fk_studio_projects_song_id_songs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_version_id"],
            ["song_versions.id"],
            name=op.f("fk_studio_projects_source_version_id_song_versions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_projects")),
        sa.UniqueConstraint("song_id", name=op.f("uq_studio_projects_song_id")),
    )
    op.create_index(
        op.f("ix_studio_projects_workspace_id"), "studio_projects", ["workspace_id"], unique=False
    )
    op.create_table(
        "studio_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        *_stamps(),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_studio_jobs_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_jobs_project_id_studio_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_jobs")),
    )
    op.create_index(
        op.f("ix_studio_jobs_workspace_id"), "studio_jobs", ["workspace_id"], unique=False
    )
    op.create_index(op.f("ix_studio_jobs_project_id"), "studio_jobs", ["project_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_studio_jobs_project_id"), table_name="studio_jobs")
    op.drop_index(op.f("ix_studio_jobs_workspace_id"), table_name="studio_jobs")
    op.drop_table("studio_jobs")
    op.drop_index(op.f("ix_studio_projects_workspace_id"), table_name="studio_projects")
    op.drop_table("studio_projects")
