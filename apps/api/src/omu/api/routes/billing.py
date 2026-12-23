"""Billing: plan checkout, customer portal, summary, and the Stripe webhook endpoint."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request, status

from omu.api.deps import PrincipalDep, SessionDep, get_settings_dep
from omu.api.schemas import (
    BillingOut,
    CheckoutIn,
    LedgerEntryOut,
    PlanOut,
    RedirectOut,
    SubscriptionOut,
)
from omu.billing import service
from omu.billing.service import PriceMap
from omu.billing.stripe_gateway import StripeGateway, verify_webhook
from omu.config import Settings
from omu.observability import get_logger

router = APIRouter(tags=["billing"])
log = get_logger(__name__)
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def get_gateway(request: Request) -> StripeGateway:
    gateway: StripeGateway | None = request.app.state.stripe
    if gateway is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "billing is not configured")
    return gateway


GatewayDep = Annotated[StripeGateway, Depends(get_gateway)]


def _prices(settings: Settings) -> PriceMap:
    return PriceMap(pro=settings.stripe_price_id_pro, studio=settings.stripe_price_id_studio)


@router.get("/v1/billing")
async def billing_summary(s: SessionDep, p: PrincipalDep, settings: SettingsDep) -> BillingOut:
    data = await service.summary(s, p)
    sub = data["subscription"]
    sub_out = SubscriptionOut.model_validate(sub) if sub else None
    if sub_out and sub and sub.status == "past_due" and sub.past_due_since:
        sub_out.grace_ends_at = sub.past_due_since + timedelta(days=settings.billing_grace_days)
    ledger = []
    for line in data["recent_ledger"]:
        out = LedgerEntryOut.model_validate(line.entry)
        out.song_id, out.song_title = line.song_id, line.song_title
        out.generation_kind, out.entry_stage = line.generation_kind, line.entry_stage
        ledger.append(out)
    return BillingOut(
        plan=data["plan"],
        credits=data["credits"],
        subscription=sub_out,
        recent_ledger=ledger,
        plans=[
            PlanOut(
                plan=x.plan,
                price_usd_month=x.price_usd_month,
                monthly_credits=x.monthly_credits,
                one_time_credits=x.one_time_credits,
                rollover_cap=service.ROLLOVER_CAP_MULTIPLIER * x.monthly_credits,
            )
            for x in data["plans"]
        ],
    )


@router.post("/v1/billing/checkout")
async def checkout(
    body: CheckoutIn, s: SessionDep, p: PrincipalDep, gateway: GatewayDep, settings: SettingsDep
) -> RedirectOut:
    try:
        url = await service.start_checkout(
            s, p, gateway, _prices(settings), plan=body.plan, web_app_url=settings.web_app_url
        )
    except service.AlreadySubscribed as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except service.BillingError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return RedirectOut(url=url)


@router.post("/v1/billing/portal")
async def portal(
    s: SessionDep, p: PrincipalDep, gateway: GatewayDep, settings: SettingsDep
) -> RedirectOut:
    try:
        url = await service.portal_url(s, p, gateway, web_app_url=settings.web_app_url)
    except service.NoCustomer as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return RedirectOut(url=url)


@router.post("/webhooks/stripe", include_in_schema=False)
async def stripe_webhook(
    request: Request, s: SessionDep, gateway: GatewayDep, settings: SettingsDep
) -> dict[str, str]:
    secret = settings.stripe_webhook_secret.get_secret_value()
    if not secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "webhook secret not configured")
    payload = await request.body()
    try:
        event = verify_webhook(payload, request.headers.get("stripe-signature", ""), secret)
    except (ValueError, stripe.SignatureVerificationError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid signature") from exc

    bound = log.bind(event_id=event["id"], event_type=event["type"])
    try:
        outcome = await service.process_event(
            s, gateway, _prices(settings), event, grace=timedelta(days=settings.billing_grace_days)
        )
        await s.commit()
    except Exception:
        await s.rollback()
        bound.exception("stripe.webhook_failed")  # 500 -> Stripe retries with backoff
        raise
    bound.info("stripe.webhook_processed", outcome=outcome)
    return {"outcome": outcome}
