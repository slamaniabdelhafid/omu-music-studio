"""song message seq

Revision ID: f6a3f81251bc
Revises: d0be43ad9638
Create Date: 2026-10-18 02:33:35.540943

Messages are ordered by a database-assigned sequence instead of created_at (D-045). Hand-edited:
autogenerate would add the identity column in one step, which numbers existing rows in physical
order. Instead the column is added empty, backfilled in the order the app showed until now
(created_at, then id), and only then turned into an identity whose next value follows the
backfill.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f6a3f81251bc"
down_revision: str | Sequence[str] | None = "d0be43ad9638"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("song_messages", sa.Column("seq", sa.BigInteger(), nullable=True))
    op.execute(
        """
        UPDATE song_messages AS m
        SET seq = ordered.n
        FROM (
            SELECT id, row_number() OVER (ORDER BY created_at, id) AS n FROM song_messages
        ) AS ordered
        WHERE m.id = ordered.id
        """
    )
    op.alter_column("song_messages", "seq", nullable=False)
    op.execute("ALTER TABLE song_messages ALTER COLUMN seq ADD GENERATED ALWAYS AS IDENTITY")
    # The identity starts at 1; move it past the backfilled values (is_called=false: the next
    # nextval returns exactly this value).
    op.execute(
        "SELECT setval(pg_get_serial_sequence('song_messages', 'seq'),"
        " COALESCE((SELECT max(seq) FROM song_messages), 0) + 1, false)"
    )
    op.drop_index(op.f("ix_song_messages_song_created"), table_name="song_messages")
    op.create_index("ix_song_messages_song_seq", "song_messages", ["song_id", "seq"], unique=False)
    op.create_unique_constraint(op.f("uq_song_messages_seq"), "song_messages", ["seq"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("uq_song_messages_seq"), "song_messages", type_="unique")
    op.drop_index("ix_song_messages_song_seq", table_name="song_messages")
    op.create_index(
        op.f("ix_song_messages_song_created"),
        "song_messages",
        ["song_id", "created_at"],
        unique=False,
    )
    op.drop_column("song_messages", "seq")
