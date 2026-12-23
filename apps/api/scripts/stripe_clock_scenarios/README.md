# Stripe test-clock billing scenarios (sandbox only)

Live checks of renewal and failed-payment billing against the Stripe sandbox. They need the API
running on :8000, `stripe listen --forward-to localhost:8000/webhooks/stripe` running, Postgres up,
and a `sk_test_` key in `.env` (they refuse live keys).

```bash
cd apps/api
PYTHONPATH=scripts/stripe_clock_scenarios uv run python scripts/stripe_clock_scenarios/clock_renewal.py
PYTHONPATH=scripts/stripe_clock_scenarios uv run python scripts/stripe_clock_scenarios/clock_failure.py
```

Each run creates a fresh dev workspace and a Stripe test clock (left in the sandbox to inspect;
delete it from the dashboard when done). Two steps are simulated rather than done by Stripe:
redelivery is a signed re-post of the real `invoice.paid` event (same id and a new id), and grace
expiry runs the hourly job with `now` moved forward, because grace is measured in real time.
