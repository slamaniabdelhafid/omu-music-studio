"""LLM calls made outside a pipeline run (D-083): the chat router and the regeneration quote.

A pipeline stage records its LLM cost on its `stage_outputs` row, which is unique per
(generation, stage). A chat message or a quote belongs to no generation and can happen many
times, so its cost is one row here. The spend estimate adds both, so these calls count against
the spend cap like any stage (services/gpu_spend.py).
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from omu.db.base import Base, TimestampMixin, UUIDPkMixin


class LlmCall(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "llm_calls"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    song_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("songs.id", ondelete="SET NULL"), index=True
    )
    task: Mapped[str] = mapped_column(String(32))  # edit_router | regeneration_quote | ...
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))  # None: no known price
    duration_ms: Mapped[int | None]
