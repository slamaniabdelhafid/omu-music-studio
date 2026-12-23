"""Stripe subscription mirror, webhook idempotency, and the credit ledger."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from omu.db.base import Base, TimestampMixin, UUIDPkMixin
from omu.db.models.enums import LedgerReason, Plan, str_enum


class Subscription(UUIDPkMixin, TimestampMixin, Base):
    """Mirror of a Stripe subscription. Written only from verified webhook events."""

    __tablename__ = "subscriptions"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    stripe_subscription_id: Mapped[str] = mapped_column(String(64), unique=True)
    stripe_price_id: Mapped[str] = mapped_column(String(64))
    plan: Mapped[Plan] = mapped_column(str_enum(Plan))
    status: Mapped[str] = mapped_column(String(32))  # Stripe's status string, verbatim
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_at_period_end: Mapped[bool] = mapped_column(default=False)
    # First observed failed payment of the current past_due spell; starts the grace period.
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StripeEvent(Base):
    """Processed webhook events, keyed by Stripe's event id: makes handling idempotent."""

    __tablename__ = "stripe_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CreditLedgerEntry(UUIDPkMixin, Base):
    """Append-only credit ledger; a workspace's balance is SUM(delta).

    Generations/trainings reserve credits (negative delta) when queued and get a refund
    entry (positive delta) if they fail. `idempotency_key` makes every grant/reserve/refund
    safe to retry (e.g. `grant:<stripe invoice id>`, `reserve:<generation id>`).
    """

    __tablename__ = "credit_ledger"
    __table_args__ = (Index("ix_credit_ledger_workspace_created", "workspace_id", "created_at"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    delta: Mapped[int]
    reason: Mapped[LedgerReason] = mapped_column(str_enum(LedgerReason))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    generation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("generations.id", ondelete="SET NULL")
    )
    training_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("training_jobs.id", ondelete="SET NULL")
    )
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
