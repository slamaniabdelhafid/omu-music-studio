"""Map a verified Clerk identity to our User + personal Workspace, provisioning on first use."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from omu.auth.clerk import ClerkClaims
from omu.billing import credits
from omu.billing.plans import PLANS
from omu.db.models import User, Workspace, WorkspaceMember
from omu.db.models.enums import MemberRole, Plan


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    clerk_user_id: str
    workspace_id: uuid.UUID
    plan: Plan
    is_admin: bool
    # False in personal mode: runs cost nothing and write no ledger rows (D-040).
    charges_credits: bool = True


async def _load(
    session: AsyncSession, clerk_user_id: str, *, charges_credits: bool
) -> Principal | None:
    row = (
        await session.execute(
            select(User, Workspace)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
            .where(User.clerk_user_id == clerk_user_id)
        )
    ).first()
    if row is None:
        return None
    user, workspace = row
    return Principal(
        user.id, user.clerk_user_id, workspace.id, workspace.plan, user.is_admin, charges_credits
    )


async def resolve_principal(
    session: AsyncSession, claims: ClerkClaims, *, personal_mode: bool = False
) -> Principal:
    """`personal_mode`: runs are free and no Free-plan grant is written (D-040)."""
    charges = not personal_mode
    existing = await _load(session, claims.user_id, charges_credits=charges)
    if existing is not None:
        return existing

    # First request from this Clerk user: create user, personal workspace, membership, and
    # the one-time Free grant atomically. ON CONFLICT makes concurrent first requests safe:
    # the loser blocks on the winner's insert, then simply re-reads.
    user_id = await session.scalar(
        insert(User)
        .values(id=uuid.uuid4(), clerk_user_id=claims.user_id, is_admin=False)
        .on_conflict_do_nothing(index_elements=["clerk_user_id"])
        .returning(User.id)
    )
    if user_id is None:
        await session.rollback()
        loaded = await _load(session, claims.user_id, charges_credits=charges)
        if loaded is None:
            raise RuntimeError("user provisioning race did not resolve")
        return loaded

    workspace = Workspace(id=uuid.uuid4(), name="My Studio", plan=Plan.FREE)
    session.add(workspace)
    await session.flush()
    session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user_id, role=MemberRole.OWNER))
    if charges:
        await credits.grant(
            session,
            workspace.id,
            PLANS[Plan.FREE].one_time_credits,
            idempotency_key=f"grant:free-signup:{workspace.id}",
            note="one-time Free plan grant",
        )
    await session.commit()
    return Principal(user_id, claims.user_id, workspace.id, Plan.FREE, False, charges)


# --- Local single-user auth (AUTH_MODE=local, personal mode only; D-041) ---

# The built-in owner's identity. The colon keeps it apart from real Clerk ids ("user_...").
LOCAL_OWNER_ID = "local:owner"


class LocalOwnerMissing(LookupError):
    """LOCAL_OWNER_WORKSPACE_ID names a workspace that doesn't exist or has no owner."""


async def load_workspace_owner(
    session: AsyncSession, workspace_id: uuid.UUID, *, charges_credits: bool
) -> Principal | None:
    row = (
        await session.execute(
            select(User, Workspace)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
            .where(Workspace.id == workspace_id, WorkspaceMember.role == MemberRole.OWNER)
            .order_by(WorkspaceMember.created_at)
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    user, workspace = row
    return Principal(
        user.id, user.clerk_user_id, workspace.id, workspace.plan, user.is_admin, charges_credits
    )


async def resolve_local_owner(
    session: AsyncSession, *, workspace_id: uuid.UUID | None, personal_mode: bool
) -> Principal:
    """The one principal of local mode. With `workspace_id`, act as that existing workspace's
    owner and write nothing; otherwise provision the built-in owner through the normal
    (race-safe) first-request path."""
    if workspace_id is None:
        claims = ClerkClaims(user_id=LOCAL_OWNER_ID, session_id=None)
        return await resolve_principal(session, claims, personal_mode=personal_mode)
    owner = await load_workspace_owner(session, workspace_id, charges_credits=not personal_mode)
    if owner is None:
        raise LocalOwnerMissing(f"LOCAL_OWNER_WORKSPACE_ID={workspace_id} has no owner")
    return owner
