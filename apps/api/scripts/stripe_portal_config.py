"""Configure the Stripe Customer Portal for OMU (D-038).

Lets paying users switch between the Pro and Studio prices and cancel at the end of the
period. Plan switches use `always_invoice` proration: Stripe invoices the difference at once,
and our `invoice.paid` handler (billing_reason `subscription_update`) tops up the extra monthly
credits on an upgrade; a downgrade leaves a credit on the customer's next bill and grants nothing.

    cd apps/api
    uv run python scripts/stripe_portal_config.py            # sandbox (sk_test_ keys only)
    uv run python scripts/stripe_portal_config.py --live     # the live account, deliberately

Updates the account's default portal configuration in place; safe to re-run. Prints only
the settings, never keys.
"""

from __future__ import annotations

import sys

import stripe

from omu.config import get_settings


def main() -> None:
    settings = get_settings()
    key = settings.stripe_secret_key.get_secret_value()
    live = "--live" in sys.argv
    if key.startswith("sk_live_") and not live:
        sys.exit("refusing to change the live account without --live")
    if not key.startswith(("sk_test_", "sk_live_")):
        sys.exit("STRIPE_SECRET_KEY is not a Stripe secret key")

    c = stripe.StripeClient(key)
    price_ids = [settings.stripe_price_id_pro, settings.stripe_price_id_studio]
    # One seat per subscription: OMU's credits assume quantity 1, so quantity isn't adjustable.
    products = [
        {
            "product": str(c.v1.prices.retrieve(pid).product),
            "prices": [pid],
            "adjustable_quantity": {"enabled": False},
        }
        for pid in price_ids
    ]
    features = {
        "subscription_update": {
            "enabled": True,
            "default_allowed_updates": ["price"],
            "proration_behavior": "always_invoice",
            "products": products,
        },
        "subscription_cancel": {"enabled": True, "mode": "at_period_end"},
        "payment_method_update": {"enabled": True},
        "invoice_history": {"enabled": True},
    }
    configs = c.v1.billing_portal.configurations.list({"limit": 20}).data
    default = next((x for x in configs if x.is_default), None)
    if default is None:
        default = c.v1.billing_portal.configurations.create({"features": features})
    else:
        default = c.v1.billing_portal.configurations.update(default.id, {"features": features})

    # Products are only returned when expanded.
    stored = c.v1.billing_portal.configurations.retrieve(
        default.id, {"expand": ["features.subscription_update.products"]}
    )
    f = stored.features
    sold = f.subscription_update.to_dict().get("products") or []
    print(
        f"{'live' if key.startswith('sk_live_') else 'sandbox'} portal configuration updated: "
        f"switch plans={f.subscription_update.enabled} "
        f"(proration={f.subscription_update.proration_behavior}, "
        f"{len(sold)} products, quantity adjustable="
        f"{any(x['adjustable_quantity']['enabled'] for x in sold)}), "
        f"cancel={f.subscription_cancel.enabled} ({f.subscription_cancel.mode})"
    )


if __name__ == "__main__":
    main()
