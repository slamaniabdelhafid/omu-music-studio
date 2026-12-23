"""Thin boundary around the Stripe API.

Webhook payloads are rendered in the *account's* API version, which can differ from the
version this SDK pins. So handlers never parse event payloads beyond type + object id: they
re-fetch the object through this gateway (pinned version), which also makes processing
independent of event delivery order. Parsing below matches the shapes observed on
2026-09-30.endive (periods on subscription items; invoice subscription under `parent`;
line price under `pricing.price_details`), with fallbacks for the older top-level fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import stripe


@dataclass(frozen=True)
class SubscriptionInfo:
    id: str
    customer_id: str
    status: str
    price_id: str
    period_start: int | None
    period_end: int | None
    cancel_at_period_end: bool
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class InvoiceLine:
    price_id: str | None
    period_start: int | None
    proration: bool


@dataclass(frozen=True)
class InvoiceInfo:
    id: str
    customer_id: str
    subscription_id: str | None
    billing_reason: str | None
    status: str
    lines: list[InvoiceLine]


@dataclass(frozen=True)
class CheckoutInfo:
    id: str
    customer_id: str | None
    subscription_id: str | None
    client_reference_id: str | None


# Subscription statuses that mean "this customer is (or is about to be) subscribed".
LIVE_SUBSCRIPTION_STATUSES = frozenset({"active", "trialing", "past_due", "unpaid", "incomplete"})


class StripeGateway(Protocol):
    async def create_customer(self, *, workspace_id: str) -> str: ...

    async def create_checkout_session(
        self,
        *,
        customer_id: str,
        price_id: str,
        workspace_id: str,
        success_url: str,
        cancel_url: str,
    ) -> str: ...

    async def create_portal_session(self, *, customer_id: str, return_url: str) -> str: ...

    async def has_live_subscription(self, *, customer_id: str) -> bool:
        """Stripe's own view: any subscription for this customer that isn't over (including
        one whose first payment is still going through), even before our webhook lands."""
        ...

    async def expire_open_checkouts(self, *, customer_id: str) -> int:
        """Expire this customer's unfinished Checkout sessions so only the newest can be paid."""
        ...

    async def get_subscription(self, subscription_id: str) -> SubscriptionInfo: ...

    async def get_invoice(self, invoice_id: str) -> InvoiceInfo: ...

    async def get_checkout_session(self, session_id: str) -> CheckoutInfo: ...


def _id(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value.get("id"))


def parse_subscription(d: dict[str, Any]) -> SubscriptionInfo:
    item = d["items"]["data"][0]
    return SubscriptionInfo(
        id=d["id"],
        customer_id=_id(d["customer"]) or "",
        status=d["status"],
        price_id=_id(item["price"]) or "",
        period_start=item.get("current_period_start") or d.get("current_period_start"),
        period_end=item.get("current_period_end") or d.get("current_period_end"),
        cancel_at_period_end=bool(d.get("cancel_at_period_end")),
        metadata=dict(d.get("metadata") or {}),
    )


def parse_invoice(d: dict[str, Any]) -> InvoiceInfo:
    parent = d.get("parent") or {}
    sub_id = _id((parent.get("subscription_details") or {}).get("subscription")) or _id(
        d.get("subscription")
    )
    lines = []
    for line in (d.get("lines") or {}).get("data", []):
        pricing = line.get("pricing") or {}
        price = (pricing.get("price_details") or {}).get("price") or _id(line.get("price"))
        item_details = (line.get("parent") or {}).get("subscription_item_details") or {}
        proration = bool(item_details.get("proration", line.get("proration", False)))
        lines.append(InvoiceLine(_id(price), (line.get("period") or {}).get("start"), proration))
    return InvoiceInfo(
        id=d["id"],
        customer_id=_id(d["customer"]) or "",
        subscription_id=sub_id,
        billing_reason=d.get("billing_reason"),
        status=d.get("status") or "",
        lines=lines,
    )


class RealStripeGateway:
    def __init__(self, secret_key: str) -> None:
        self._c = stripe.StripeClient(secret_key)

    async def create_customer(self, *, workspace_id: str) -> str:
        customer = await self._c.v1.customers.create_async(
            {"metadata": {"workspace_id": workspace_id}},
            {"idempotency_key": f"omu-customer-{workspace_id}"},
        )
        return customer.id

    async def create_checkout_session(
        self,
        *,
        customer_id: str,
        price_id: str,
        workspace_id: str,
        success_url: str,
        cancel_url: str,
    ) -> str:
        session = await self._c.v1.checkout.sessions.create_async(
            {
                "mode": "subscription",
                "customer": customer_id,
                "line_items": [{"price": price_id, "quantity": 1}],
                "client_reference_id": workspace_id,
                "subscription_data": {"metadata": {"workspace_id": workspace_id}},
                "success_url": success_url,
                "cancel_url": cancel_url,
            }
        )
        if not session.url:
            raise RuntimeError("Stripe returned a checkout session without a URL")
        return session.url

    async def has_live_subscription(self, *, customer_id: str) -> bool:
        subs = await self._c.v1.subscriptions.list_async(
            {"customer": customer_id, "status": "all", "limit": 20}
        )
        return any(x.status in LIVE_SUBSCRIPTION_STATUSES for x in subs.data)

    async def expire_open_checkouts(self, *, customer_id: str) -> int:
        sessions = await self._c.v1.checkout.sessions.list_async(
            {"customer": customer_id, "status": "open", "limit": 20}
        )
        for session in sessions.data:
            await self._c.v1.checkout.sessions.expire_async(session.id)
        return len(sessions.data)

    async def create_portal_session(self, *, customer_id: str, return_url: str) -> str:
        session = await self._c.v1.billing_portal.sessions.create_async(
            {"customer": customer_id, "return_url": return_url}
        )
        return session.url

    async def get_subscription(self, subscription_id: str) -> SubscriptionInfo:
        sub = await self._c.v1.subscriptions.retrieve_async(subscription_id)
        return parse_subscription(sub.to_dict())

    async def get_invoice(self, invoice_id: str) -> InvoiceInfo:
        inv = await self._c.v1.invoices.retrieve_async(invoice_id)
        return parse_invoice(inv.to_dict())

    async def get_checkout_session(self, session_id: str) -> CheckoutInfo:
        cs = (await self._c.v1.checkout.sessions.retrieve_async(session_id)).to_dict()
        return CheckoutInfo(
            id=cs["id"],
            customer_id=_id(cs.get("customer")),
            subscription_id=_id(cs.get("subscription")),
            client_reference_id=cs.get("client_reference_id"),
        )


def verify_webhook(payload: bytes, signature_header: str, secret: str) -> dict[str, Any]:
    """Verify Stripe's signature (and timestamp tolerance); return the event as a dict.
    Raises ValueError / stripe.SignatureVerificationError on failure."""
    event = stripe.Webhook.construct_event(payload, signature_header, secret)
    result: dict[str, Any] = event.to_dict()
    return result
