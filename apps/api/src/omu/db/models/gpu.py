"""GPU sessions on the rented pod: when it ran, at what rate, what it cost (D-059).

Machine-level, not per workspace: the pod is the owner's, shared by every run. A session is
opened when the pod is started (scripts/gpu.py, or found running by the PC's guard) and
closed when it stops, whoever stopped it.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from omu.db.base import Base, TimestampMixin, UUIDPkMixin


class GpuSession(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "gpu_sessions"

    pod_id: Mapped[str] = mapped_column(String(64), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hourly_rate_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))  # set when it stops
    # owner | idle_pc | session_cap | budget | external (stopped outside OMU, e.g. the pod's
    # own idle watchdog or the RunPod console)
    stopped_by: Mapped[str | None] = mapped_column(String(32))
    notes: Mapped[str | None] = mapped_column(Text)


class GpuVolume(UUIDPkMixin, TimestampMixin, Base):
    """A RunPod network volume: billed for its size from creation until deletion, running or
    not (D-065). Recorded by the owner with `gpu.py volume`, never read from RunPod."""

    __tablename__ = "gpu_volumes"

    name: Mapped[str] = mapped_column(String(64), unique=True)
    data_center: Mapped[str | None] = mapped_column(String(32))
    size_gb: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    usd_per_gb_month: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)


class GpuPod(UUIDPkMixin, TimestampMixin, Base):
    """A pod from creation to termination (D-065). A stopped (not terminated) pod can still be
    charged for its disk; OMU counts that time at STOPPED_POD_USD_PER_HOUR, and reports it as
    unknown while that rate isn't set from RunPod's billing page."""

    __tablename__ = "gpu_pods"

    pod_id: Mapped[str] = mapped_column(String(64), unique=True)
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    terminated_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)


class SpendReconciliation(UUIDPkMixin, TimestampMixin, Base):
    """What a provider's own billing says was used, as the owner reported it (D-065). The bill
    wins: anything it shows beyond OMU's estimate for the same period is added to spend."""

    __tablename__ = "spend_reconciliations"

    provider: Mapped[str] = mapped_column(String(32))  # runpod
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    credit_start_usd: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    credit_left_usd: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    notes: Mapped[str | None] = mapped_column(Text)
