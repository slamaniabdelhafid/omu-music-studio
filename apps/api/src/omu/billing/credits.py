"""Credit ledger operations. All server-side; balance is never client-reported.

Concurrency: `reserve` locks the workspace row (SELECT ... FOR NO KEY UPDATE) before reading the
balance, so two concurrent submissions can't both spend the last credits. Every entry has an
idempotency key, so retries (job re-delivery, webhook replays) never double-charge or
double-refund.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from omu.db.models import CreditLedgerEntry, Workspace
from omu.db.models.enums import LedgerReason


class InsufficientCredits(Exception):
    def __init__(self, needed: int, balance: int) -> None:
        super().__init__(f"needs {needed} credits, balance is {balance}")
        self.needed = needed
        self.balance = balance


async def balance(session: AsyncSession, workspace_id: uuid.UUID) -> int:
    total = await session.scalar(
        select(func.coalesce(func.sum(CreditLedgerEntry.delta), 0)).where(
            CreditLedgerEntry.workspace_id == workspace_id
        )
    )
    return int(total or 0)


async def _append(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    delta: int,
    reason: LedgerReason,
    idempotency_key: str,
    generation_id: uuid.UUID | None = None,
    training_job_id: uuid.UUID | None = None,
    note: str | None = None,
) -> bool:
    """Insert a ledger entry; returns False if this idempotency key was already applied."""
    stmt = (
        insert(CreditLedgerEntry)
        .values(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            delta=delta,
            reason=reason,
            idempotency_key=idempotency_key,
            generation_id=generation_id,
            training_job_id=training_job_id,
            note=note,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(CreditLedgerEntry.id)
    )
    return (await session.scalar(stmt)) is not None


async def grant(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    amount: int,
    *,
    idempotency_key: str,
    note: str | None = None,
) -> bool:
    return await _append(
        session,
        workspace_id=workspace_id,
        delta=amount,
        reason=LedgerReason.PLAN_GRANT,
        idempotency_key=idempotency_key,
        note=note,
    )


async def reserve_for_generation(
    session: AsyncSession, workspace_id: uuid.UUID, generation_id: uuid.UUID, cost: int
) -> None:
    """Debit `cost` credits for a generation, or raise InsufficientCredits.
    Must be called inside the transaction that creates the generation."""
    # FOR NO KEY UPDATE serializes concurrent reservations on this workspace but, unlike
    # FOR UPDATE, doesn't conflict with the KEY SHARE locks taken by inserting rows that
    # reference the workspace (songs, generations) — FOR UPDATE deadlocks there.
    await session.execute(
        select(Workspace.id)
        .where(Workspace.id == workspace_id)
        .with_for_update(key_share=True)  # -> FOR NO KEY UPDATE
    )
    current = await balance(session, workspace_id)
    if current < cost:
        raise InsufficientCredits(cost, current)
    await _append(
        session,
        workspace_id=workspace_id,
        delta=-cost,
        reason=LedgerReason.GENERATION_RESERVE,
        idempotency_key=f"reserve:generation:{generation_id}",
        generation_id=generation_id,
    )


async def refund_generation(
    session: AsyncSession, workspace_id: uuid.UUID, generation_id: uuid.UUID, amount: int
) -> bool:
    if amount <= 0:
        return False
    return await _append(
        session,
        workspace_id=workspace_id,
        delta=amount,
        reason=LedgerReason.GENERATION_REFUND,
        idempotency_key=f"refund:generation:{generation_id}",
        generation_id=generation_id,
    )
