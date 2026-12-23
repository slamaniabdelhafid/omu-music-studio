"""Users, workspaces (the tenant + billing entity, see DECISIONS D-001), membership."""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from omu.db.base import Base, TimestampMixin, UUIDPkMixin
from omu.db.models.enums import MemberRole, Plan, str_enum


class User(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "users"

    clerk_user_id: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str | None] = mapped_column(String(320))
    display_name: Mapped[str | None] = mapped_column(String(200))
    is_admin: Mapped[bool] = mapped_column(default=False)

    memberships: Mapped[list[WorkspaceMember]] = relationship(back_populates="user")


class Workspace(UUIDPkMixin, TimestampMixin, Base):
    """Owns all tenant data and the Stripe customer/subscription.

    `plan` is a denormalized cache of the active subscription's plan, written only by the
    Stripe webhook handler (never from client input).
    """

    __tablename__ = "workspaces"

    name: Mapped[str] = mapped_column(String(200))
    plan: Mapped[Plan] = mapped_column(str_enum(Plan), default=Plan.FREE)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64), unique=True)

    members: Mapped[list[WorkspaceMember]] = relationship(back_populates="workspace")


class WorkspaceMember(TimestampMixin, Base):
    __tablename__ = "workspace_members"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[MemberRole] = mapped_column(str_enum(MemberRole), default=MemberRole.OWNER)

    workspace: Mapped[Workspace] = relationship(back_populates="members")
    user: Mapped[User] = relationship(back_populates="memberships")
