"""Scenario 2: failed renewal payment, grace period, expiry, recovery (Stripe test clock)."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta

from clock_common import SM, ST, C, advance, link_customer, new_workspace, state, wait_for

from omu.billing.service import expire_grace_periods


async def main() -> None:
    results = []
    ws = await new_workspace("failure")
    clock = C.v1.test_helpers.test_clocks.create(
        {"frozen_time": int(time.time()), "name": "OMU failed-payment scenario"}
    )
    cus = C.v1.customers.create({"test_clock": clock.id, "metadata": {"workspace_id": str(ws)}})
    await link_customer(ws, cus.id)
    good = C.v1.payment_methods.attach("pm_card_visa", {"customer": cus.id})
    C.v1.customers.update(cus.id, {"invoice_settings": {"default_payment_method": good.id}})
    sub = C.v1.subscriptions.create(
        {
            "customer": cus.id,
            "items": [{"price": ST.stripe_price_id_pro}],
            "metadata": {"workspace_id": str(ws)},
        }
    )
    s1 = await wait_for(ws, lambda st: st["plan"] == "pro" and st["credits"] == 165, "month 1 paid")
    results.append(("Month 1 paid", "Pro, 165", f"{s1['plan']}, {s1['credits']}"))

    # From now on every charge declines.
    bad = C.v1.payment_methods.attach("pm_card_chargeCustomerFail", {"customer": cus.id})
    C.v1.customers.update(cus.id, {"invoice_settings": {"default_payment_method": bad.id}})

    period_end = sub["items"]["data"][0]["current_period_end"]
    advance(clock.id, period_end + 3 * 3600)
    s2 = await wait_for(ws, lambda st: st["sub_status"] == "past_due", "first failure -> past_due")
    first_since = s2["past_due_since"]
    results.append(
        (
            "Renewal charge fails",
            "past_due, grace starts, plan stays Pro, no grant",
            f"{s2['sub_status']}, past_due_since={first_since:%H:%M:%S}Z, {s2['plan']}, {s2['credits']}",
        )
    )

    # Let Stripe's Smart Retries try again a few days later (still failing).
    invoice = next(
        i
        for i in C.v1.invoices.list({"subscription": sub.id, "limit": 5}).data
        if i.billing_reason == "subscription_cycle"
    )
    attempts_before = invoice.attempt_count
    advance(clock.id, period_end + 4 * 86400)
    invoice = C.v1.invoices.retrieve(invoice.id)
    await asyncio.sleep(12)  # let the retry's webhooks arrive
    s3 = await state(ws)
    results.append(
        (
            "Stripe retries, fails again",
            "past_due_since unchanged",
            f"attempts {attempts_before} -> {invoice.attempt_count}, past_due_since={s3['past_due_since']:%H:%M:%S}Z "
            f"({'unchanged' if s3['past_due_since'] == first_since else 'CHANGED'}), status {s3['sub_status']}",
        )
    )

    # Grace is measured in real time from the first failure: run the hourly job as if 6 and 8 days passed.
    six = await expire_grace_periods(SM, now=first_since + timedelta(days=6))
    s4 = await state(ws)
    eight = await expire_grace_periods(SM, now=first_since + timedelta(days=8))
    s5 = await state(ws)
    results.append(("Grace job at +6 days", "still Pro", f"{s4['plan']} (changed: {len(six)})"))
    results.append(
        (
            "Grace job at +8 days",
            "Free, credits kept",
            f"{s5['plan']}, {s5['credits']} (changed: {len(eight)})",
        )
    )

    # The member fixes their card and the open invoice is paid.
    good2 = C.v1.payment_methods.attach("pm_card_visa", {"customer": cus.id})
    C.v1.customers.update(cus.id, {"invoice_settings": {"default_payment_method": good2.id}})
    C.v1.invoices.pay(invoice.id, {"payment_method": good2.id})
    s6 = await wait_for(
        ws, lambda st: st["plan"] == "pro" and st["credits"] != s5["credits"], "recovery"
    )
    results.append(
        (
            "Pay the open invoice",
            "Pro restored, grant min(150, 300 - 165) = +135",
            f"{s6['plan']}, {s6['ledger'][-1][0]:+d} -> {s6['credits']}, status {s6['sub_status']}, past_due_since={s6['past_due_since']}",
        )
    )

    print("RESULTS")
    for r in results:
        print(" | ".join(r))
    print("CLOCK", clock.id, "CUSTOMER", cus.id, "SUB", sub.id, "WORKSPACE", ws)


asyncio.run(main())
