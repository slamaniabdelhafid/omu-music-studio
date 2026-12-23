"""Billing: checkout, portal, and webhook-driven plan/credit state.

Webhooks are signed with a test secret and verified by the real Stripe SDK; the Stripe API
itself is replaced by a fake gateway whose objects the tests mutate (as Stripe would) before
sending the corresponding event.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from omu.billing import service
from omu.billing.stripe_gateway import (
    LIVE_SUBSCRIPTION_STATUSES,
    CheckoutInfo,
    InvoiceInfo,
    InvoiceLine,
    SubscriptionInfo,
)
from omu.db.models import Subscription
from omu.db.session import get_sessionmaker
from omu.main import create_app
from omu.providers.registry import Providers
from tests.integration.conftest import _KEY, ISSUER, ORIGIN, RecordingQueue, isolated_settings

pytestmark = pytest.mark.integration


@pytest.fixture
def mode() -> str:
    """Billing exists only in SaaS mode (D-040): no personal-mode run of this module."""
    return "saas"


WHSEC = "whsec_test_secret"
PRO, STUDIO = "price_pro_test", "price_studio_test"
P1, P2 = 1_790_000_000, 1_792_600_000  # two consecutive period starts
Auth = Callable[[str], dict[str, str]]


class FakeStripe:
    def __init__(self) -> None:
        self.customers: dict[str, str] = {}  # customer -> workspace
        self.subs: dict[str, SubscriptionInfo] = {}
        self.invoices: dict[str, InvoiceInfo] = {}
        self.sessions: dict[str, CheckoutInfo] = {}
        self.checkout_calls: list[dict[str, str]] = []
        self.open_sessions: dict[str, list[int]] = {}  # customer -> open session numbers
        self.expired_sessions: list[int] = []

    async def create_customer(self, *, workspace_id: str) -> str:
        cid = f"cus_{len(self.customers) + 1}"
        self.customers[cid] = workspace_id
        return cid

    async def create_checkout_session(self, **kw: str) -> str:
        self.checkout_calls.append(kw)
        self.open_sessions.setdefault(kw["customer_id"], []).append(len(self.checkout_calls))
        return f"https://checkout.stripe.test/{len(self.checkout_calls)}"

    async def has_live_subscription(self, *, customer_id: str) -> bool:
        return any(
            x.customer_id == customer_id and x.status in LIVE_SUBSCRIPTION_STATUSES
            for x in self.subs.values()
        )

    async def expire_open_checkouts(self, *, customer_id: str) -> int:
        expired = self.open_sessions.pop(customer_id, [])
        self.expired_sessions.extend(expired)
        return len(expired)

    async def create_portal_session(self, *, customer_id: str, return_url: str) -> str:
        return f"https://billing.stripe.test/{customer_id}"

    async def get_subscription(self, subscription_id: str) -> SubscriptionInfo:
        return self.subs[subscription_id]

    async def get_invoice(self, invoice_id: str) -> InvoiceInfo:
        return self.invoices[invoice_id]

    async def get_checkout_session(self, session_id: str) -> CheckoutInfo:
        return self.sessions[session_id]

    # helpers to mutate "Stripe-side" state
    def set_sub(
        self, sub_id: str, customer: str, price: str, status: str, start: int, **kw: Any
    ) -> None:
        self.subs[sub_id] = SubscriptionInfo(
            sub_id,
            customer,
            status,
            price,
            start,
            start + 2_600_000,
            kw.get("cancel", False),
            {"workspace_id": self.customers.get(customer, "")},
        )

    def set_invoice(
        self,
        inv_id: str,
        customer: str,
        sub_id: str,
        reason: str,
        price: str,
        start: int,
        status: str = "paid",
        proration: bool = False,
    ) -> None:
        self.invoices[inv_id] = InvoiceInfo(
            inv_id, customer, sub_id, reason, status, [InvoiceLine(price, start, proration)]
        )


@pytest.fixture
def fake() -> FakeStripe:
    return FakeStripe()


@pytest.fixture
async def bclient(providers: Providers, fake: FakeStripe) -> AsyncIterator[AsyncClient]:
    from omu.auth.clerk import ClerkVerifier

    settings = isolated_settings(
        stripe_webhook_secret=SecretStr(WHSEC),
        stripe_price_id_pro=PRO,
        stripe_price_id_studio=STUDIO,
        # Billing only exists outside personal mode (D-040).
        personal_mode=False,
        auth_mode_setting="clerk",
    )
    verifier = ClerkVerifier(
        issuer=ISSUER, authorized_parties=[ORIGIN], key_resolver=lambda _t: _KEY.public_key()
    )
    app = create_app(
        settings,
        providers=providers,
        verifier=verifier,
        job_queue=RecordingQueue(),
        stripe_gateway=fake,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _signed(event: dict[str, Any], secret: str = WHSEC) -> tuple[bytes, dict[str, str]]:
    payload = json.dumps(event).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return payload, {"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"}


async def send(
    c: AsyncClient, event_type: str, object_id: str, event_id: str | None = None
) -> dict[str, Any]:
    event = {
        "id": event_id or f"evt_{uuid.uuid4().hex}",
        "object": "event",
        "type": event_type,
        "data": {"object": {"id": object_id}},
    }
    payload, headers = _signed(event)
    r = await c.post("/webhooks/stripe", content=payload, headers=headers)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def me(c: AsyncClient, auth: Auth, who: str = "user_b") -> dict[str, Any]:
    return dict((await c.get("/v1/billing", headers=auth(who))).json())


async def subscribe(
    c: AsyncClient, fake: FakeStripe, auth: Auth, price: str = PRO, who: str = "user_b"
) -> tuple[str, str]:
    """Checkout → Stripe creates sub + first invoice → webhooks."""
    plan = "pro" if price == PRO else "studio"
    r = await c.post("/v1/billing/checkout", json={"plan": plan}, headers=auth(who))
    assert r.status_code == 200, r.text
    call = fake.checkout_calls[-1]
    cus, ws = call["customer_id"], call["workspace_id"]
    sub_id = f"sub_{uuid.uuid4().hex[:8]}"
    fake.sessions["cs_1"] = CheckoutInfo("cs_1", cus, sub_id, ws)
    fake.set_sub(sub_id, cus, price, "active", P1)
    fake.set_invoice(f"in_{sub_id}_1", cus, sub_id, "subscription_create", price, P1)
    assert (await send(c, "checkout.session.completed", "cs_1"))["outcome"] == "subscription_synced"
    assert (await send(c, "customer.subscription.created", sub_id))[
        "outcome"
    ] == "subscription_synced"
    await send(c, "invoice.paid", f"in_{sub_id}_1")
    return cus, sub_id


# --- Webhook security -------------------------------------------------------------------------


async def test_webhook_rejects_bad_signatures(bclient: AsyncClient) -> None:
    event = {"id": "evt_x", "type": "invoice.paid", "data": {"object": {"id": "in_x"}}}
    payload, headers = _signed(event, secret="whsec_wrong")
    assert (
        await bclient.post("/webhooks/stripe", content=payload, headers=headers)
    ).status_code == 400
    assert (await bclient.post("/webhooks/stripe", content=payload)).status_code == 400
    payload, headers = _signed(event)
    tampered = payload.replace(b"in_x", b"in_y")
    assert (
        await bclient.post("/webhooks/stripe", content=tampered, headers=headers)
    ).status_code == 400


async def test_webhook_unconfigured_secret_is_503(client: AsyncClient) -> None:
    # default test app: no webhook secret in settings (and no gateway) -> refuse, don't guess
    payload, headers = _signed({"id": "evt_x", "type": "x", "data": {"object": {"id": "y"}}})
    assert (
        await client.post("/webhooks/stripe", content=payload, headers=headers)
    ).status_code == 503


# --- Lifecycle --------------------------------------------------------------------------------


async def test_subscribe_grants_monthly_credits_once(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    assert (await me(bclient, auth))["credits"] == 15  # free one-time grant
    _, sub_id = await subscribe(bclient, fake, auth)
    state = await me(bclient, auth)
    assert state["plan"] == "pro" and state["credits"] == 15 + 150
    assert state["subscription"]["status"] == "active"

    # Replayed event id and a re-delivered (new id) invoice event both grant nothing
    assert (await send(bclient, "invoice.paid", f"in_{sub_id}_1"))["outcome"] == "nothing_to_grant"
    assert (await me(bclient, auth))["credits"] == 165


async def test_duplicate_event_id_is_ignored(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    _, sub_id = await subscribe(bclient, fake, auth)
    first = await send(bclient, "customer.subscription.updated", sub_id, event_id="evt_same")
    again = await send(bclient, "customer.subscription.updated", sub_id, event_id="evt_same")
    assert first["outcome"] == "subscription_synced" and again["outcome"] == "duplicate"


async def test_renewal_grant_is_capped_at_twice_the_allowance(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)  # 15 free + 150 = 165
    fake.set_sub(sub_id, cus, PRO, "active", P2)
    fake.set_invoice("in_renew", cus, sub_id, "subscription_cycle", PRO, P2)
    # cap = 2 x 150 = 300 -> grant min(150, 300 - 165) = 135
    assert (await send(bclient, "invoice.paid", "in_renew"))["outcome"] == "granted:135:capped"
    assert (await me(bclient, auth))["credits"] == 300


async def test_rollover_cap_uses_current_balance(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    for _ in range(20):  # spend 100 -> 65 left
        r = await bclient.post("/v1/songs", json={"input": {"prompt": "x"}}, headers=auth("user_b"))
        assert r.status_code == 202
    fake.set_sub(sub_id, cus, PRO, "active", P2)
    fake.set_invoice("in_renew", cus, sub_id, "subscription_cycle", PRO, P2)
    assert (await send(bclient, "invoice.paid", "in_renew"))["outcome"] == "granted:150"
    assert (await me(bclient, auth))["credits"] == 215


async def test_capped_period_is_not_regranted_after_spending(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    fake.set_sub(sub_id, cus, PRO, "active", P2)
    fake.set_invoice("in_p2", cus, sub_id, "subscription_cycle", PRO, P2)
    await send(bclient, "invoice.paid", "in_p2")  # -> 300 (at cap)
    p3 = P2 + 2_600_000
    fake.set_sub(sub_id, cus, PRO, "active", p3)
    fake.set_invoice("in_p3", cus, sub_id, "subscription_cycle", PRO, p3)
    assert (await send(bclient, "invoice.paid", "in_p3"))["outcome"] == "granted:0:capped"

    for _ in range(10):  # spend 50
        await bclient.post("/v1/songs", json={"input": {"prompt": "x"}}, headers=auth("user_b"))
    # Stripe re-delivers the same invoice under a new event id: the period is already used
    assert (await send(bclient, "invoice.paid", "in_p3"))["outcome"] == "nothing_to_grant"
    assert (await me(bclient, auth))["credits"] == 250


async def test_upgrade_tops_up_difference_and_downgrade_grants_nothing(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    fake.set_sub(sub_id, cus, STUDIO, "active", P1)
    fake.set_invoice("in_up", cus, sub_id, "subscription_update", STUDIO, P1, proration=True)
    await send(bclient, "customer.subscription.updated", sub_id)
    assert (await send(bclient, "invoice.paid", "in_up"))["outcome"] == "granted:250"
    state = await me(bclient, auth)
    assert state["plan"] == "studio" and state["credits"] == 15 + 400

    fake.set_sub(sub_id, cus, PRO, "active", P1)
    fake.set_invoice("in_down", cus, sub_id, "subscription_update", PRO, P1, proration=True)
    await send(bclient, "customer.subscription.updated", sub_id)
    assert (await send(bclient, "invoice.paid", "in_down"))["outcome"] == "nothing_to_grant"
    state = await me(bclient, auth)
    assert state["plan"] == "pro" and state["credits"] == 15 + 400


async def _expire(days: float) -> list[Any]:
    return await service.expire_grace_periods(
        get_sessionmaker(), now=datetime.now(UTC) + timedelta(days=days)
    )


async def _fail_payment(bclient: AsyncClient, fake: FakeStripe, cus: str, sub_id: str) -> None:
    fake.set_sub(sub_id, cus, PRO, "past_due", P2)
    fake.set_invoice("in_fail", cus, sub_id, "subscription_cycle", PRO, P2, status="open")
    outcome = await send(bclient, "invoice.payment_failed", "in_fail")
    assert outcome["outcome"] == "payment_failed_synced"


async def test_failed_payment_keeps_plan_during_grace_then_drops_to_free(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    await _fail_payment(bclient, fake, cus, sub_id)
    state = await me(bclient, auth)
    assert state["plan"] == "pro" and state["subscription"]["status"] == "past_due"
    assert state["credits"] == 165  # grace keeps the plan, but grants only come from paid invoices
    async with get_sessionmaker()() as s:
        since = await s.scalar(select(Subscription.past_due_since))
    assert since is not None
    grace_end = datetime.fromisoformat(state["subscription"]["grace_ends_at"])
    assert grace_end == since + timedelta(days=7)  # the UI shows when the plan would drop
    caps = {p["plan"]: p["rollover_cap"] for p in state["plans"]}
    assert caps == {"free": 0, "pro": 300, "studio": 800}
    # Checkout is blocked while past_due: fix the payment method in the portal instead
    r = await bclient.post("/v1/billing/checkout", json={"plan": "studio"}, headers=auth("user_b"))
    assert r.status_code == 409

    assert await _expire(days=6) == []  # still inside the 7-day grace
    assert (await me(bclient, auth))["plan"] == "pro"
    assert len(await _expire(days=7.01)) == 1
    assert (await me(bclient, auth))["plan"] == "free"
    assert await _expire(days=8) == []  # idempotent

    # Paying later restores the plan and grants that period (capped: 165 + 135 = 300)
    fake.set_sub(sub_id, cus, PRO, "active", P2)
    fake.set_invoice("in_fail", cus, sub_id, "subscription_cycle", PRO, P2, status="paid")
    await send(bclient, "invoice.paid", "in_fail")
    state = await me(bclient, auth)
    assert state["plan"] == "pro" and state["credits"] == 300


async def test_repeated_failures_do_not_extend_grace(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    await _fail_payment(bclient, fake, cus, sub_id)
    async with get_sessionmaker()() as s:
        first = await s.scalar(select(Subscription.past_due_since))
    await send(bclient, "invoice.payment_failed", "in_fail")  # Stripe retry fails again
    await send(bclient, "customer.subscription.updated", sub_id)
    async with get_sessionmaker()() as s:
        assert await s.scalar(select(Subscription.past_due_since)) == first


async def test_exhausted_stripe_retries_end_grace_immediately(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    await _fail_payment(bclient, fake, cus, sub_id)
    fake.set_sub(sub_id, cus, PRO, "unpaid", P2)  # Stripe gave up before our 7 days
    await send(bclient, "customer.subscription.updated", sub_id)
    assert (await me(bclient, auth))["plan"] == "free"


async def test_cancellation_returns_to_free_and_allows_resubscribe(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    assert (
        await bclient.post("/v1/billing/checkout", json={"plan": "studio"}, headers=auth("user_b"))
    ).status_code == 409
    fake.set_sub(sub_id, cus, PRO, "canceled", P1)
    await send(bclient, "customer.subscription.deleted", sub_id)
    state = await me(bclient, auth)
    assert state["plan"] == "free"
    r = await bclient.post("/v1/billing/checkout", json={"plan": "studio"}, headers=auth("user_b"))
    assert r.status_code == 200
    assert len(fake.customers) == 1  # customer reused, not duplicated


async def test_events_out_of_order_converge_on_stripe_state(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    cus, sub_id = await subscribe(bclient, fake, auth)
    fake.set_sub(sub_id, cus, PRO, "canceled", P1)  # latest truth at Stripe
    # An older "updated" event arrives after the cancellation: we re-fetch, so it can't revive it
    await send(bclient, "customer.subscription.deleted", sub_id)
    await send(bclient, "customer.subscription.updated", sub_id)
    assert (await me(bclient, auth))["plan"] == "free"


async def test_events_for_unknown_customers_and_mismatched_checkout_are_ignored(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    fake.set_sub("sub_stranger", "cus_unknown", PRO, "active", P1)
    assert (await send(bclient, "customer.subscription.created", "sub_stranger"))[
        "outcome"
    ] == "unmatched"

    # Workspace A's checkout session claiming workspace B is rejected
    await bclient.post("/v1/billing/checkout", json={"plan": "pro"}, headers=auth("user_a"))
    cus_a = fake.checkout_calls[-1]["customer_id"]
    other_ws = (await bclient.get("/v1/me", headers=auth("user_b"))).json()["workspace_id"]
    fake.sessions["cs_evil"] = CheckoutInfo("cs_evil", cus_a, "sub_x", other_ws)
    assert (await send(bclient, "checkout.session.completed", "cs_evil"))[
        "outcome"
    ] == "checkout_mismatch"
    assert (await me(bclient, auth, "user_b"))["plan"] == "free"


async def test_credits_from_plan_are_spendable(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    await subscribe(bclient, fake, auth)
    for _ in range(33):  # 165 credits / 5 per generation
        r = await bclient.post("/v1/songs", json={"input": {"prompt": "x"}}, headers=auth("user_b"))
        assert r.status_code == 202
    r = await bclient.post("/v1/songs", json={"input": {"prompt": "x"}}, headers=auth("user_b"))
    assert r.status_code == 402


async def test_portal_requires_a_billing_account(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    assert (await bclient.post("/v1/billing/portal", headers=auth("user_b"))).status_code == 409
    await subscribe(bclient, fake, auth)
    r = await bclient.post("/v1/billing/portal", headers=auth("user_b"))
    assert r.status_code == 200 and r.json()["url"].startswith("https://billing.stripe.test/")


async def test_checkout_input_validation(bclient: AsyncClient, auth: Auth) -> None:
    for plan in ("free", "enterprise"):
        r = await bclient.post("/v1/billing/checkout", json={"plan": plan}, headers=auth("user_b"))
        assert r.status_code == 422, plan
    assert (await bclient.post("/v1/billing/checkout", json={"plan": "pro"})).status_code == 401


async def test_second_checkout_is_refused_while_stripe_confirms_the_first(
    bclient: AsyncClient, fake: FakeStripe, auth: Auth
) -> None:
    r = await bclient.post("/v1/billing/checkout", json={"plan": "pro"}, headers=auth("user_b"))
    assert r.status_code == 200, r.text
    cus = fake.checkout_calls[-1]["customer_id"]

    # Pressing again before paying replaces the unfinished session: only one can be paid.
    r = await bclient.post("/v1/billing/checkout", json={"plan": "studio"}, headers=auth("user_b"))
    assert r.status_code == 200 and fake.expired_sessions == [1]
    assert fake.open_sessions[cus] == [2]

    # Paid on Stripe, webhook not here yet: the DB still says Free, but Stripe knows.
    fake.set_sub("sub_pending", cus, PRO, "active", 1_790_000_000)
    assert (await me(bclient, auth))["plan"] == "free"
    calls = len(fake.checkout_calls)
    r = await bclient.post("/v1/billing/checkout", json={"plan": "pro"}, headers=auth("user_b"))
    assert r.status_code == 409 and len(fake.checkout_calls) == calls

    # A first payment still going through ("incomplete") also counts as running.
    fake.set_sub("sub_pending", cus, PRO, "incomplete", 1_790_000_000)
    r = await bclient.post("/v1/billing/checkout", json={"plan": "pro"}, headers=auth("user_b"))
    assert r.status_code == 409
    # An abandoned first payment doesn't block a fresh start.
    fake.set_sub("sub_pending", cus, PRO, "incomplete_expired", 1_790_000_000)
    r = await bclient.post("/v1/billing/checkout", json={"plan": "pro"}, headers=auth("user_b"))
    assert r.status_code == 200
