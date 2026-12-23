"use client";

/**
 * Development-only design preview of the billing screen with SAMPLE data (no account, no API,
 * no Stripe). Used for visual QA and the impeccable audit/critique. 404s in production.
 * States: ?state=free|pro|past_due|ending|new|capped|low|loading|error|success|unconfirmed
 */
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { BillingView } from "@/components/billing/billing-view";
import { AppRailView } from "@/components/shell/app-rail";
import type { Schemas } from "@/lib/api/client";

const COSTS: Schemas["CostsOut"] = { full_generation: 5, cheap_regeneration: 1, voice_training: 50 };
const ago = (h: number) => new Date(Date.now() - h * 3600_000).toISOString();
const ahead = (d: number) => new Date(Date.now() + d * 86400_000).toISOString();
const PLANS: Schemas["PlanOut"][] = [
  { plan: "free", price_usd_month: 0, monthly_credits: 0, one_time_credits: 15, rollover_cap: 0 },
  { plan: "pro", price_usd_month: 12, monthly_credits: 150, one_time_credits: 0, rollover_cap: 300 },
  { plan: "studio", price_usd_month: 29, monthly_credits: 400, one_time_credits: 0, rollover_cap: 800 },
];

type L = Schemas["LedgerEntryOut"];
const line = (delta: number, reason: L["reason"], h: number, extra: Partial<L> = {}): L => ({
  delta, reason, note: null, generation_id: null, created_at: ago(h), song_id: null, song_title: null,
  generation_kind: null, entry_stage: null, ...extra,
});
const song = (id: string, title: string, kind: "create" | "regenerate" = "create", entry: Schemas["Stage"] = "direction") => ({
  song_id: id, song_title: title, generation_kind: kind, entry_stage: entry, generation_id: `g-${id}-${entry}`,
});

function data(state: string): Schemas["BillingOut"] {
  const paidLedger: L[] = [
    line(-1, "generation_reserve", 0.6, song("s1", "Neon on the Wet Road", "regenerate", "selection")),
    line(-5, "generation_reserve", 3, song("s1", "Neon on the Wet Road", "regenerate", "blueprint")),
    line(5, "generation_refund", 26, song("s4", "Low Tide Waltz")),
    line(-5, "generation_reserve", 26.2, song("s4", "Low Tide Waltz")),
    line(-5, "generation_reserve", 27, song("s1", "Neon on the Wet Road")),
    line(-1, "generation_reserve", 24 * 4, song("s2", "Kitchen Light at 3 A.M.", "regenerate", "mixing")),
    line(-5, "generation_reserve", 24 * 4.1, song("s2", "Kitchen Light at 3 A.M.")),
    line(state === "capped" ? 0 : 150, "plan_grant", 24 * 6, {
      note: state === "capped" ? "pro monthly credits (subscription_cycle, invoice in_1); capped at 300 (entitled to 150)" : "pro monthly credits (subscription_create, invoice in_1)",
    }),
    line(-5, "generation_reserve", 24 * 9, song("s5", "Second-Hand Summer")),
    line(15, "plan_grant", 24 * 12, { note: "one-time Free plan grant" }),
  ];
  const base = { plans: PLANS, recent_ledger: paidLedger };
  const sub = (over: Partial<Schemas["SubscriptionOut"]>): Schemas["SubscriptionOut"] => ({
    plan: "pro", status: "active", current_period_end: ahead(24), cancel_at_period_end: false, grace_ends_at: null, ...over,
  });
  switch (state) {
    case "new":
      return { plan: "free", credits: 15, subscription: null, plans: PLANS, recent_ledger: [line(15, "plan_grant", 0.1, { note: "one-time Free plan grant" })] };
    case "free":
    case "low":
    case "success":
    case "unconfirmed":
      return { ...base, plan: "free", credits: 4, subscription: null, recent_ledger: paidLedger.slice(2).filter((l) => l.reason !== "plan_grant" || l.delta === 15) };
    case "past_due":
      return { ...base, plan: "pro", credits: 142, subscription: sub({ status: "past_due", grace_ends_at: ahead(5) }) };
    case "ending":
      return { ...base, plan: "pro", credits: 142, subscription: sub({ cancel_at_period_end: true }) };
    case "capped":
      return { ...base, plan: "pro", credits: 291, subscription: sub({}) };
    default:
      return { ...base, plan: "pro", credits: 142, subscription: sub({}) };
  }
}

function Preview() {
  const state = useSearchParams().get("state") ?? "pro";
  const d = data(state);
  return (
    <div className="flex h-dvh overflow-hidden">
      <AppRailView pathname="/billing" me={{ credits: d.credits, plan: d.plan }} showAccount={false} />
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden max-sm:pb-16">
        <p className="shrink-0 bg-n6 px-8 py-1.5 text-xs text-n2">Design preview with sample data. No real account or payments.</p>
        <div className="min-h-0 flex-1 overflow-y-auto">
          <BillingView
            billing={state === "loading" || state === "error" ? undefined : d}
            loading={state === "loading"}
            error={state === "error"}
            onReload={() => {}}
            costs={COSTS}
            afterCheckout={state === "success" ? "confirming" : state === "unconfirmed" ? "unconfirmed" : null}
            testMode
            redirecting={null}
            redirectError={null}
            onCheckout={() => {}}
            onPortal={() => {}}
          />
        </div>
      </main>
    </div>
  );
}

export default function BillingPreviewPage() {
  return (
    <Suspense>
      <Preview />
    </Suspense>
  );
}
