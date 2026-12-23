"""Scenario 3: switching plans the way the Customer Portal does (always_invoice proration).

Pro -> Studio mid-period: Stripe invoices the difference at once and OMU tops up the extra
monthly credits (150 -> 400: +250). Studio -> Pro: Stripe leaves a credit for the next bill
and OMU grants nothing (credits already granted are kept).
"""

from __future__ import annotations

import asyncio
import time

from clock_common import ST, C, link_customer, new_workspace, wait_for


async def main() -> None:
    results = []
    ws = await new_workspace("switch")
    clock = C.v1.test_helpers.test_clocks.create(
        {"frozen_time": int(time.time()), "name": "OMU plan switch scenario"}
    )
    cus = C.v1.customers.create({"test_clock": clock.id, "metadata": {"workspace_id": str(ws)}})
    await link_customer(ws, cus.id)
    pm = C.v1.payment_methods.attach("pm_card_visa", {"customer": cus.id})
    C.v1.customers.update(cus.id, {"invoice_settings": {"default_payment_method": pm.id}})
    sub = C.v1.subscriptions.create(
        {
            "customer": cus.id,
            "items": [{"price": ST.stripe_price_id_pro}],
            "metadata": {"workspace_id": str(ws)},
        }
    )
    s1 = await wait_for(ws, lambda st: st["plan"] == "pro" and st["credits"] == 165, "Pro")
    results.append(("Subscribe to Pro", "pro, 15 + 150 = 165", f"{s1['plan']}, {s1['credits']}"))

    item = sub["items"].data[0].id

    def switch(price: str) -> None:
        C.v1.subscriptions.update(
            sub.id,
            {
                "items": [{"id": item, "price": price}],
                "proration_behavior": "always_invoice",
            },
        )

    switch(ST.stripe_price_id_studio)
    s2 = await wait_for(ws, lambda st: st["plan"] == "studio" and st["credits"] == 415, "Studio")
    results.append(
        ("Upgrade to Studio", "studio, 165 + 250 = 415", f"{s2['plan']}, {s2['credits']}")
    )

    switch(ST.stripe_price_id_pro)
    s3 = await wait_for(ws, lambda st: st["plan"] == "pro", "back to Pro")
    await asyncio.sleep(8)  # let any downgrade invoice webhook land before reading credits
    s3 = await wait_for(ws, lambda st: st["plan"] == "pro", "back to Pro")
    results.append(
        ("Downgrade to Pro", "pro, 415 (nothing granted)", f"{s3['plan']}, {s3['credits']}")
    )
    upcoming = C.v1.invoices.list({"customer": cus.id, "limit": 5}).data
    credit = sum(i.amount_due for i in upcoming if i.billing_reason == "subscription_update")

    print("| Step | Expected | Observed |\n|---|---|---|")
    for step, want, got in results:
        print(f"| {step} | {want} | {got} |")
    print(f"Update invoices due (cents, upgrade charge + downgrade credit): {credit}")
    print(f"test clock {clock.id} left in the sandbox for inspection")


if __name__ == "__main__":
    asyncio.run(main())
