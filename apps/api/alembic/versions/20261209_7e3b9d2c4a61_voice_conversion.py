"""voice conversion on voice_profiles (D-161, D-162)

Revision ID: 7e3b9d2c4a61
Revises: 5d1a7c3e9f20
Create Date: 2026-12-09 18:00:00

Adds the converter, its settings, the trained model and the owner's target clip. Nullable
columns only (settings has a server default): existing rows and the LoRA path are unchanged.
The new asset kinds (voice_model, voice_stem) need no change: assets.kind is a VARCHAR(32).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "7e3b9d2c4a61"
down_revision: str | Sequence[str] | None = "5d1a7c3e9f20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("voice_profiles", sa.Column("converter", sa.String(length=32), nullable=True))
    op.add_column(
        "voice_profiles",
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    for col in ("model_asset_id", "target_asset_id"):
        op.add_column("voice_profiles", sa.Column(col, sa.Uuid(), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_voice_profiles_{col}_assets"),
            "voice_profiles",
            "assets",
            [col],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    for col in ("target_asset_id", "model_asset_id"):
        op.drop_constraint(
            op.f(f"fk_voice_profiles_{col}_assets"), "voice_profiles", type_="foreignkey"
        )
        op.drop_column("voice_profiles", col)
    op.drop_column("voice_profiles", "settings")
    op.drop_column("voice_profiles", "converter")
