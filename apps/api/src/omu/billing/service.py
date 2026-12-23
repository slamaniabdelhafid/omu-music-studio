"""Subscriptions: Checkout, Customer Portal, and webhook-driven state sync.

Stripe is the source of truth for payment state; the DB mirrors it only from verified
webhooks (never from the client). Entitlement rules (DECISIONS D-026, D-027, D-028):
- workspace.plan = best plan among its *entitled* subscriptions: `active`/`trialing`, or
  `past_due` for at most GRACE (7 days) after the first failed payment. Anything else
  (unpaid, canceled, incomplete, past_due beyond grace...) means Free. An hourly cron
  re-evaluates expired grace periods, since no webhook fires when a grace period ends.
- Monthly credits come only from paid invoices, once per subscription period. The period's
  entitlement is the plan's monthly allowance (an upgrade mid-period adds the allowance
  difference; a downgrade or replay adds nothing), and every grant is capped so the balance
  never exceeds 2x the plan's allowance: grant = min(entitlement, cap - balance). Unused
  credits roll over; the one-time Free grant never expires; cancelling keeps the balance.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from omu.auth.principal import Principal
from omu.billing import credits
from omu.billing.plans import PLANS
from omu.billing.stripe_gateway import StripeGateway, SubscriptionInfo
from omu.db.models import (
    CreditLedgerEntry,
    Generation,
    Song,
    StripeEvent,
    Subscription,
    Workspace,
)
from omu.db.models.enums import GenerationKind, Plan, Stage
from omu.observability import get_logger

log = get_logger("omu.billing")

ENTITLED_STATUSES = {"active", "trialing"}
# Statuses that block starting a new checkout (fix payment in the portal instead).
BLOCKING_STATUSES = ENTITLED_STATUSES | {"past_due"}
DEFAULT_GRACE = timedelta(days=7)
ROLLOVER_CAP_MULTIPLIER = 2
_RANK = {Plan.FREE: 0, Plan.PRO: 1, Plan.STUDIO: 2}
GRANTING_REASONS = {"subscription_create", "subscription_cycle", "subscription_update"}


class BillingError(Exception):
    pass


class AlreadySubscribed(BillingError):
    pass


class NoCustomer(BillingError):
    pass


@dataclass(frozen=True)
class PriceMap:
    pro: str
    studio: str

    def plan_for(self, price_id: str | None) -> Plan | None:
        return {self.pro: Plan.PRO, self.studio: Plan.STUDIO}.get(price_id or "")

    def price_for(self, plan: Plan) -> str:
        price = {Plan.PRO: self.pro, Plan.STUDIO: self.studio}.get(plan)
        if not price:
            raise BillingError(f"no Stripe price configured for {plan.value}")
        return price


async def _lock_workspace(s: AsyncSession, workspace_id: uuid.UUID) -> Workspace:
    ws = await s.scalar(
        select(Workspace).where(Workspace.id == workspace_id).with_for_update(key_share=True)
    )
    if ws is None:
        raise BillingError("workspace not found")
    return ws


async def _blocking_subscription(s: AsyncSession, workspace_id: uuid.UUID) -> Subscription | None:
    return await s.scalar(
        select(Subscription).where(
            Subscription.workspace_id == workspace_id,
            Subscription.status.in_(BLOCKING_STATUSES),
        )
    )


def is_entitled(sub: Subscription, now: datetime, grace: timedelta = DEFAULT_GRACE) -> bool:
    if sub.status in ENTITLED_STATUSES:
        return True
    return (
        sub.status == "past_due"
        and sub.past_due_since is not None
        and now - sub.past_due_since < grace
    )


async def recompute_plan(
    s: AsyncSession, ws: Workspace, *, now: datetime, grace: timedelta = DEFAULT_GRACE
) -> Plan:
    """Set workspace.plan from its subscriptions. Caller holds the workspace lock."""
    subs = await s.scalars(select(Subscription).where(Subscription.workspace_id == ws.id))
    entitled = [sub.plan for sub in subs if is_entitled(sub, now, grace)]
    previous = ws.plan
    ws.plan = max(entitled, key=_RANK.__getitem__, default=Plan.FREE)
    if ws.plan != previous:
        log.info(
            "billing.plan_changed", workspace_id=str(ws.id), old=previous.value, new=ws.plan.value
        )
    return ws.plan


# --- User-initiated -------------------------------------------------------------------------


async def start_checkout(
    s: AsyncSession,
    p: Principal,
    gateway: StripeGateway,
    prices: PriceMap,
    *,
    plan: Plan,
    web_app_url: str,
) -> str:
    if plan not in (Plan.PRO, Plan.STUDIO):
        raise BillingError("only paid plans can be purchased")
    price_id = prices.price_for(plan)
    ws = await _lock_workspace(s, p.workspace_id)
    if await _blocking_subscription(s, ws.id) is not None:
        raise AlreadySubscribed(
            "already subscribed; change plans or fix payment in the billing portal"
        )
    if ws.stripe_customer_id is None:
        ws.stripe_customer_id = await gateway.create_customer(workspace_id=str(ws.id))
    else:
        # Our DB learns about a paid checkout only when the webhook lands. Ask Stripe directly
        # so a second press in that gap (or in another tab) can't start a second subscription.
        if await gateway.has_live_subscription(customer_id=ws.stripe_customer_id):
            raise AlreadySubscribed(
                "a subscription is already in place or being confirmed; give it a moment"
            )
        await gateway.expire_open_checkouts(customer_id=ws.stripe_customer_id)
    customer_id = ws.stripe_customer_id
    # The workspace row stays locked until the session exists, so concurrent requests queue
    # here and each one expires the session the previous one created.
    url = await gateway.create_checkout_session(
        customer_id=customer_id,
        price_id=price_id,
        workspace_id=str(ws.id),
        success_url=f"{web_app_url}/billing?checkout=success",
        cancel_url=f"{web_app_url}/billing?checkout=cancelled",
    )
    await s.commit()
    return url


async def portal_url(
    s: AsyncSession, p: Principal, gateway: StripeGateway, *, web_app_url: str
) -> str:
    customer_id = await s.scalar(
        select(Workspace.stripe_customer_id).where(Workspace.id == p.workspace_id)
    )
    if not customer_id:
        raise NoCustomer("no billing account yet; subscribe to a plan first")
    return await gateway.create_portal_session(
        customer_id=customer_id, return_url=f"{web_app_url}/billing?from=portal"
    )


@dataclass
class LedgerLine:
    entry: CreditLedgerEntry
    song_id: uuid.UUID | None
    song_title: str | None
    generation_kind: GenerationKind | None
    entry_stage: Stage | None


async def summary(s: AsyncSession, p: Principal) -> dict[str, Any]:
    ws = await s.get(Workspace, p.workspace_id)
    assert ws is not None
    sub = await s.scalar(
        select(Subscription)
        .where(Subscription.workspace_id == ws.id)
        .order_by(Subscription.updated_at.desc())
    )
    # Each charge or refund names the song and the kind of run it paid for (the statement view).
    ledger = (
        await s.execute(
            select(CreditLedgerEntry, Song.id, Song.title, Generation.kind, Generation.entry_stage)
            .outerjoin(Generation, Generation.id == CreditLedgerEntry.generation_id)
            .outerjoin(Song, Song.id == Generation.song_id)
            .where(CreditLedgerEntry.workspace_id == ws.id)
            .order_by(CreditLedgerEntry.created_at.desc())
            .limit(50)
        )
    ).all()
    return {
        "plan": ws.plan,
        "credits": await credits.balance(s, ws.id),
        "subscription": sub,
        "recent_ledger": [
            LedgerLine(entry, song_id, title, kind, entry_stage)
            for entry, song_id, title, kind, entry_stage in ledger
        ],
        "plans": list(PLANS.values()),
    }


# --- Webhooks -------------------------------------------------------------------------------


async def _workspace_for_customer(
    s: AsyncSession, customer_id: str, metadata: dict[str, str]
) -> Workspace | None:
    ws = await s.scalar(select(Workspace).where(Workspace.stripe_customer_id == customer_id))
    if ws is not None:
        return ws
    # Fallback for a customer we haven't linked yet: trust only our own metadata, and only
    # if that workspace isn't already linked to a different customer.
    raw = metadata.get("workspace_id")
    try:
        ws_id = uuid.UUID(raw) if raw else None
    except ValueError:
        return None
    if ws_id is None:
        return None
    ws = await s.get(Workspace, ws_id)
    if ws is None or (ws.stripe_customer_id and ws.stripe_customer_id != customer_id):
        return None
    ws.stripe_customer_id = customer_id
    return ws


async def sync_subscription(
    s: AsyncSession,
    gateway: StripeGateway,
    prices: PriceMap,
    subscription_id: str,
    *,
    now: datetime | None = None,
    grace: timedelta = DEFAULT_GRACE,
) -> tuple[Workspace, SubscriptionInfo, Plan | None] | None:
    now = now or datetime.now(UTC)
    info = await gateway.get_subscription(subscription_id)
    ws = await _workspace_for_customer(s, info.customer_id, info.metadata)
    if ws is None:
        log.warning("stripe.subscription_unmatched", subscription_id=info.id)
        return None
    ws = await _lock_workspace(s, ws.id)
    plan = prices.plan_for(info.price_id)
    if plan is None:
        log.error("stripe.unknown_price", price_id=info.price_id, subscription_id=info.id)
    existing = await s.scalar(
        select(Subscription).where(Subscription.stripe_subscription_id == info.id)
    )
    # Grace runs from the FIRST failure: repeated past_due syncs must not restart it.
    if info.status != "past_due":
        past_due_since = None
    elif existing is not None and existing.past_due_since is not None:
        past_due_since = existing.past_due_since
    else:
        past_due_since = now
    values = {
        "workspace_id": ws.id,
        "past_due_since": past_due_since,
        "stripe_price_id": info.price_id,
        "plan": plan or Plan.FREE,
        "status": info.status,
        "current_period_start": _ts(info.period_start),
        "current_period_end": _ts(info.period_end),
        "cancel_at_period_end": info.cancel_at_period_end,
    }
    await s.execute(
        insert(Subscription)
        .values(id=uuid.uuid4(), stripe_subscription_id=info.id, **values)
        .on_conflict_do_update(index_elements=["stripe_subscription_id"], set_=values)
    )
    ws_id = ws.id
    await s.flush()
    s.expire_all()  # the Core upsert bypassed the identity map; reload what we read next
    ws = await _lock_workspace(s, ws_id)
    await recompute_plan(s, ws, now=now, grace=grace)
    return ws, info, plan


def _ts(epoch: int | None) -> datetime | None:
    return datetime.fromtimestamp(epoch, UTC) if epoch else None


async def _grant_for_invoice(
    s: AsyncSession,
    gateway: StripeGateway,
    prices: PriceMap,
    invoice_id: str,
    *,
    grace: timedelta = DEFAULT_GRACE,
) -> str:
    inv = await gateway.get_invoice(invoice_id)
    if inv.status != "paid" or not inv.subscription_id:
        return "invoice_not_applicable"
    if inv.billing_reason not in GRANTING_REASONS:
        return "invoice_not_applicable"
    synced = await sync_subscription(s, gateway, prices, inv.subscription_id, grace=grace)
    if synced is None:
        return "unmatched"
    ws, info, plan = synced
    if plan is None:
        return "unknown_price"

    period_start = info.period_start
    if inv.billing_reason != "subscription_update":
        regular = [ln for ln in inv.lines if not ln.proration and ln.period_start]
        period_start = regular[0].period_start if regular else period_start
    # One key per (subscription, period, plan). The plans already granted for this period
    # tell us how much of the period's entitlement is used, independent of how much the cap
    # actually let through (a capped grant still "uses" its allowance).
    prefix = f"grant:sub:{info.id}:{period_start}:"
    granted_keys = await s.scalars(
        select(CreditLedgerEntry.idempotency_key).where(
            CreditLedgerEntry.workspace_id == ws.id,
            CreditLedgerEntry.idempotency_key.startswith(prefix, autoescape=True),  # ids contain _
        )
    )
    granted_plans = [Plan(k.removeprefix(prefix)) for k in granted_keys]
    used = max((PLANS[x].monthly_credits for x in granted_plans), default=0)
    allowance = PLANS[plan].monthly_credits
    entitlement = allowance - used
    if entitlement <= 0:
        return "nothing_to_grant"
    cap = ROLLOVER_CAP_MULTIPLIER * allowance
    amount = max(0, min(entitlement, cap - await credits.balance(s, ws.id)))
    # Written even when the cap leaves room for 0: it marks this period's entitlement as
    # used, so a re-delivered invoice can't grant later, after the user has spent credits.
    await credits.grant(
        s,
        ws.id,
        amount,
        idempotency_key=f"{prefix}{plan.value}",
        note=(
            f"{plan.value} monthly credits ({inv.billing_reason}, invoice {inv.id})"
            + (f"; capped at {cap} (entitled to {entitlement})" if amount < entitlement else "")
        ),
    )
    return f"granted:{amount}" + (":capped" if amount < entitlement else "")


async def expire_grace_periods(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    grace: timedelta = DEFAULT_GRACE,
) -> list[uuid.UUID]:
    """Re-evaluate plans for workspaces whose past_due grace has run out (no webhook fires
    at that moment). Returns workspaces whose plan changed."""
    now = now or datetime.now(UTC)
    async with sessionmaker() as s:
        candidates = list(
            await s.scalars(
                select(Subscription.workspace_id)
                .where(
                    Subscription.status == "past_due",
                    Subscription.past_due_since <= now - grace,
                )
                .distinct()
            )
        )
    changed = []
    for ws_id in candidates:
        async with sessionmaker() as s, s.begin():
            ws = await _lock_workspace(s, ws_id)
            before = ws.plan
            if await recompute_plan(s, ws, now=now, grace=grace) != before:
                changed.append(ws_id)
    return changed


async def process_event(
    s: AsyncSession,
    gateway: StripeGateway,
    prices: PriceMap,
    event: dict[str, Any],
    *,
    grace: timedelta = DEFAULT_GRACE,
) -> str:
    """Apply one verified webhook event. Caller commits. Idempotent by event id: the event
    marker is written in the same transaction, so a failure rolls it back and Stripe's
    retry reprocesses it."""
    event_type = event["type"]
    obj = event["data"]["object"]
    recorded = await s.scalar(
        insert(StripeEvent)
        .values(id=event["id"], type=event_type, payload={"object_id": obj.get("id")})
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(StripeEvent.id)
    )
    if recorded is None:
        return "duplicate"

    if event_type == "checkout.session.completed":
        cs = await gateway.get_checkout_session(obj["id"])
        if not cs.subscription_id or not cs.customer_id:
            return "checkout_without_subscription"
        ws = await s.scalar(select(Workspace).where(Workspace.stripe_customer_id == cs.customer_id))
        if ws is None or str(ws.id) != cs.client_reference_id:
            log.error("stripe.checkout_workspace_mismatch", session_id=cs.id)
            return "checkout_mismatch"
        await sync_subscription(s, gateway, prices, cs.subscription_id, grace=grace)
        return "subscription_synced"
    if event_type.startswith("customer.subscription."):
        return (
            "subscription_synced"
            if await sync_subscription(s, gateway, prices, obj["id"], grace=grace)
            else "unmatched"
        )
    if event_type == "invoice.paid":
        return await _grant_for_invoice(s, gateway, prices, obj["id"], grace=grace)
    if event_type == "invoice.payment_failed":
        inv = await gateway.get_invoice(obj["id"])
        if inv.subscription_id:
            await sync_subscription(s, gateway, prices, inv.subscription_id, grace=grace)
        return "payment_failed_synced"
    return "ignored"
