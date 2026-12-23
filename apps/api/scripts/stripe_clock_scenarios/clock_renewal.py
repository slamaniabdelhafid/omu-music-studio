"""Scenario 1: renewal at month two on a Stripe test clock."""

from __future__ import annotations

import asyncio
import copy
import time
import uuid

from clock_common import (
    SM,
    ST,
    C,
    advance,
    find_event,
    link_customer,
    new_workspace,
    post_signed_event,
    state,
    wait_for,
)

from omu.auth.principal import Principal
from omu.db.models.enums import Plan
from omu.pipeline.schemas import GenerationInput
from omu.services import songs as svc


async def spend(ws_id, user_clerk: str, n: int) -> None:
    """Spend credits the normal way: submit songs (they stay queued; no worker runs here)."""
    from sqlalchemy import select

    from omu.db.models import User, WorkspaceMember

    async with SM() as s:
        row = (
            (
                await s.execute(
                    select(User).join(WorkspaceMember).where(WorkspaceMember.workspace_id == ws_id)
                )
            )
            .scalars()
            .first()
        )
        p = Principal(row.id, row.clerk_user_id, ws_id, Plan.PRO, False)
    for i in range(n):
        async with SM() as s:
            await svc.create_song(
                s,
                p,
                inp=GenerationInput(prompt=f"test-clock spend {i}"),
                title=None,
                project_id=None,
            )


async def main() -> None:
    results = []
    ws = await new_workspace("renewal")
    now = int(time.time())
    clock = C.v1.test_helpers.test_clocks.create(
        {"frozen_time": now, "name": "OMU renewal scenario"}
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
    s1 = await wait_for(
        ws, lambda st: st["plan"] == "pro" and st["credits"] == 165, "first month granted"
    )
    results.append(("Month 1: subscribe", "Pro, 15 + 150 = 165", f"{s1['plan']}, {s1['credits']}"))

    # Month two: advance past the period end (+3h so Stripe finalizes and charges the invoice).
    period_end = sub["items"]["data"][0]["current_period_end"]
    advance(clock.id, period_end + 3 * 3600)
    s2 = await wait_for(ws, lambda st: st["credits"] != 165, "renewal grant")
    renew_note = s2["ledger"][-1][2]
    results.append(
        (
            "Month 2: renewal grant, 2x cap",
            "min(150, 300 - 165) = +135 -> 300",
            f"{s2['ledger'][-1][0]:+d} -> {s2['credits']} ({renew_note})",
        )
    )

    # Spend 10, then redeliver the renewal invoice.paid: once with the same event id, once as a new event id.
    await spend(ws, "", 2)
    s3 = await state(ws)
    invoices = C.v1.invoices.list({"subscription": sub.id, "limit": 5}).data
    renewal = next(i for i in invoices if i.billing_reason == "subscription_cycle")
    evt = find_event("invoice.paid", renewal.id)
    same = post_signed_event(evt)
    fresh = copy.deepcopy(evt)
    fresh["id"] = f"evt_redelivery_{uuid.uuid4().hex[:12]}"
    new_id = post_signed_event(fresh)
    s4 = await state(ws)
    results.append(("Spend 10 credits", "300 -> 290", f"{s3['credits']}"))
    results.append(
        (
            "Redeliver same event id",
            "duplicate, no grant",
            f"HTTP {same['status']} {same['body']}, balance {s4['credits']}",
        )
    )
    results.append(
        (
            "Redeliver as new event id",
            "nothing_to_grant, balance stays 290",
            f"HTTP {new_id['status']} {new_id['body']}, balance {s4['credits']}",
        )
    )

    print("RESULTS")
    for r in results:
        print(" | ".join(r))
    print("LEDGER", s4["ledger"])
    print("CLOCK", clock.id, "CUSTOMER", cus.id, "SUB", sub.id, "WORKSPACE", ws)


asyncio.run(main())
