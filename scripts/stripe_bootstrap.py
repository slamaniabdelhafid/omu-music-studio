"""Create (or find) OMU's Stripe products/prices and write their ids into .env.

Idempotent: prices are identified by lookup_key, so re-running never creates duplicates.
Refuses to run against a live-mode key. Usage (from apps/api):
    uv run python ../../scripts/stripe_bootstrap.py
"""

from __future__ import annotations

import pathlib
import re
import sys

import stripe

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"

PRODUCTS = [
    # (env var, lookup_key, product name, unit amount in cents, monthly credits)
    ("STRIPE_PRICE_ID_PRO", "omu_pro_monthly", "OMU Pro", 1200, 150),
    ("STRIPE_PRICE_ID_STUDIO", "omu_studio_monthly", "OMU Studio", 2900, 400),
]


def env_value(text: str, key: str) -> str:
    m = re.search(rf"(?m)^{key}=(.*)$", text)
    return m.group(1).strip().strip('"') if m else ""


def set_env(text: str, key: str, value: str) -> str:
    if re.search(rf"(?m)^{key}=", text):
        return re.sub(rf"(?m)^{key}=.*$", f"{key}={value}", text)
    return text.rstrip("\n") + f"\n{key}={value}\n"


def main() -> None:
    text = ENV.read_text(encoding="utf-8")
    key = env_value(text, "STRIPE_SECRET_KEY")
    if not key.startswith("sk_test_"):
        sys.exit("Refusing to run: STRIPE_SECRET_KEY is not a test-mode key (sk_test_...).")
    stripe.api_key = key

    for env_var, lookup_key, name, amount, credits in PRODUCTS:
        existing = stripe.Price.list(lookup_keys=[lookup_key], active=True, limit=1).data
        if existing:
            price = existing[0]
            print(f"{name}: found existing price {price.id}")
        else:
            product = stripe.Product.create(
                name=name,
                metadata={"omu_plan": lookup_key.split("_")[1], "monthly_credits": str(credits)},
            )
            price = stripe.Price.create(
                product=product.id,
                unit_amount=amount,
                currency="usd",
                recurring={"interval": "month"},
                lookup_key=lookup_key,
                metadata={"omu_plan": lookup_key.split("_")[1]},
            )
            print(f"{name}: created product {product.id}, price {price.id}")
        if price.unit_amount != amount or price.recurring is None or price.recurring.interval != "month":
            sys.exit(f"{name}: existing price {price.id} does not match ${amount / 100}/month")
        text = set_env(text, env_var, price.id)

    ENV.write_text(text, encoding="utf-8")
    print("Wrote STRIPE_PRICE_ID_PRO / STRIPE_PRICE_ID_STUDIO to .env")


if __name__ == "__main__":
    main()
