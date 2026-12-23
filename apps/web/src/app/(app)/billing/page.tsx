"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { BillingView, type AfterCheckout } from "@/components/billing/billing-view";
import { ApiError } from "@/lib/api/client";
import { keys, useBilling, useBillingRedirect, useMe } from "@/lib/api/hooks";

const TEST_MODE = (process.env.NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY ?? "").startsWith("pk_test_");

export default function BillingPage() {
  return (
    <Suspense>
      <BillingScreen />
    </Suspense>
  );
}

function BillingScreen() {
  const params = useSearchParams();
  const qc = useQueryClient();
  const checkout = params.get("checkout");
  const fromPortal = params.get("from") === "portal";

  // Plan changes arrive by Stripe webhook, never from the redirect itself. After returning from
  // Checkout (or the portal), poll briefly until Stripe's change shows up; give up after a minute
  // (Checkout) or 20 seconds (portal) and say so honestly.
  const [startPlan, setStartPlan] = useState<string | null>(null);
  const [gaveUp, setGaveUp] = useState(false);
  const waitingCheckout = checkout === "success";
  const billing = useBilling(!gaveUp && (waitingCheckout || fromPortal) ? 2000 : false);
  if (billing.data && startPlan === null) setStartPlan(billing.data.plan);
  const upgraded = !!billing.data && billing.data.plan !== "free";
  useEffect(() => {
    if (!waitingCheckout && !fromPortal) return;
    const stop = setTimeout(() => setGaveUp(true), waitingCheckout ? 60_000 : 20_000);
    return () => clearTimeout(stop);
  }, [waitingCheckout, fromPortal]);
  const settled = waitingCheckout ? upgraded : fromPortal && !!billing.data && billing.data.plan !== startPlan;
  useEffect(() => {
    if (settled) void qc.invalidateQueries({ queryKey: keys.me }); // the rail's balance and plan
  }, [settled, qc]);
  if (settled && !gaveUp) setGaveUp(true); // stop polling once the change has landed

  const afterCheckout: AfterCheckout =
    checkout === "cancelled" ? "cancelled" : !waitingCheckout ? null : upgraded ? "confirmed" : gaveUp ? "unconfirmed" : "confirming";

  const me = useMe();
  const go = useBillingRedirect();
  const redirecting = go.isPending ? (go.variables?.kind ?? null) : null;

  return (
    <BillingView
      billing={billing.data}
      loading={billing.isPending}
      error={billing.isError}
      onReload={() => void billing.refetch()}
      costs={me.data?.costs}
      afterCheckout={afterCheckout}
      testMode={TEST_MODE}
      redirecting={redirecting}
      redirectError={
        go.error
          ? go.error instanceof ApiError
            ? go.error.status === 409
              ? "Stripe is still confirming a payment for this account. Give it a moment, then refresh."
              : go.error.message
            : "Couldn’t open Stripe. Check your connection and try again."
          : null
      }
      onCheckout={(plan) => go.mutate({ kind: "checkout", plan })}
      onPortal={() => go.mutate({ kind: "portal" })}
    />
  );
}
