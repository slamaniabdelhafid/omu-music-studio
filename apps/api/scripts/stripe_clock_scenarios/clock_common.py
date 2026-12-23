"""Shared helpers for the Stripe test-clock billing scenarios (sandbox only)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import uuid

import httpx
import stripe
from sqlalchemy import select

from omu.auth.clerk import ClerkClaims
from omu.auth.principal import resolve_principal
from omu.billing import credits
from omu.config import get_settings
from omu.db.models import CreditLedgerEntry, Subscription, Workspace
from omu.db.session import get_sessionmaker

ST = get_settings()
KEY = ST.stripe_secret_key.get_secret_value()
assert KEY.startswith("sk_test_"), "sandbox only"
C = stripe.StripeClient(KEY)
SM = get_sessionmaker()
API = "http://localhost:8000"


async def new_workspace(tag: str) -> uuid.UUID:
    async with SM() as s:
        p = await resolve_principal(
            s, ClerkClaims(user_id=f"clock_{tag}_{uuid.uuid4().hex[:6]}", session_id=None)
        )
        return p.workspace_id


async def link_customer(ws_id: uuid.UUID, customer_id: str) -> None:
    async with SM() as s, s.begin():
        ws = await s.get(Workspace, ws_id)
        ws.stripe_customer_id = customer_id


async def state(ws_id: uuid.UUID) -> dict:
    async with SM() as s:
        ws = await s.get(Workspace, ws_id)
        sub = await s.scalar(select(Subscription).where(Subscription.workspace_id == ws_id))
        ledger = list(
            await s.scalars(
                select(CreditLedgerEntry)
                .where(CreditLedgerEntry.workspace_id == ws_id)
                .order_by(CreditLedgerEntry.created_at)
            )
        )
        return {
            "plan": ws.plan.value,
            "credits": await credits.balance(s, ws_id),
            "sub_status": sub.status if sub else None,
            "past_due_since": sub.past_due_since if sub else None,
            "ledger": [(e.delta, e.reason.value, e.note) for e in ledger],
        }


async def wait_for(ws_id: uuid.UUID, pred, label: str, timeout: float = 90) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        st = await state(ws_id)
        if pred(st):
            return st
        await asyncio.sleep(2)
    raise TimeoutError(f"timed out waiting for: {label}; last state {await state(ws_id)}")


def advance(clock_id: str, to: int) -> None:
    C.v1.test_helpers.test_clocks.advance(clock_id, {"frozen_time": to})
    for _ in range(120):
        if C.v1.test_helpers.test_clocks.retrieve(clock_id).status == "ready":
            return
        time.sleep(2)
    raise TimeoutError("test clock did not become ready")


def post_signed_event(event: dict) -> dict:
    """Deliver an event to our webhook exactly as Stripe would (signed with the real secret)."""
    secret = ST.stripe_webhook_secret.get_secret_value()
    payload = json.dumps(event, default=str).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    r = httpx.post(
        f"{API}/webhooks/stripe",
        content=payload,
        headers={"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"},
        timeout=60,
    )
    return {
        "status": r.status_code,
        "body": r.json()
        if r.headers.get("content-type", "").startswith("application/json")
        else r.text,
    }


def find_event(type_: str, object_id: str) -> dict:
    for e in C.v1.events.list({"type": type_, "limit": 50}).data:
        if e.data.object.id == object_id:
            return e.to_dict()
    raise LookupError(f"no {type_} event for {object_id}")
