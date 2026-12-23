"use client";

import { ArrowClockwise, ArrowSquareOut, WarningCircle } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import Link from "next/link";
import { useState } from "react";
import { cn } from "cn";
import { Wordmark } from "@/components/brand/wordmark";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { PageHeader, PageShell } from "@/components/ui/page";
import { Skeleton } from "@/components/ui/states";
import type { Schemas } from "@/lib/api/client";
import { changeLabel } from "@/lib/revise";

type Billing = Schemas["BillingOut"];
type Line = Billing["recent_ledger"][number];
type PlanName = Billing["plan"];

const PLAN_NAME: Record<PlanName, string> = { free: "Free", pro: "Pro", studio: "Studio" };

/** Where a return from Stripe Checkout stands: waiting for the webhook, confirmed, or still unconfirmed after a minute. */
export type AfterCheckout = "confirming" | "confirmed" | "unconfirmed" | "cancelled" | null;

export type BillingViewProps = {
  billing: Billing | undefined;
  loading: boolean;
  error: boolean;
  onReload: () => void;
  costs: Schemas["CostsOut"] | undefined;
  afterCheckout: AfterCheckout;
  testMode: boolean;
  /** Which action is opening Stripe right now, if any. */
  redirecting: "checkout" | "portal" | null;
  redirectError: string | null;
  onCheckout: (plan: "pro" | "studio") => void;
  onPortal: () => void;
};

const day = new Intl.DateTimeFormat("en", { day: "numeric", month: "short" });
const dayWithYear = new Intl.DateTimeFormat("en", { day: "numeric", month: "short", year: "numeric" });
const longDate = new Intl.DateTimeFormat("en", { weekday: "long", day: "numeric", month: "long" });
const dateTime = new Intl.DateTimeFormat("en", { weekday: "long", day: "numeric", month: "long", hour: "numeric", minute: "2-digit" });

function dayLabel(iso: string, now = new Date()): string {
  const d = new Date(iso);
  const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString();
  if (sameDay(d, now)) return "Today";
  const y = new Date(now);
  y.setDate(now.getDate() - 1);
  if (sameDay(d, y)) return "Yesterday";
  return (d.getFullYear() === now.getFullYear() ? day : dayWithYear).format(d);
}

const credits = (n: number) => `${n} credit${n === 1 ? "" : "s"}`;

/** What a statement line was for, in plain words. */
function describe(line: Line): { what: string; detail?: string } {
  switch (line.reason) {
    case "plan_grant": {
      // Grants carry the plan in their note ("pro monthly credits (...)", see billing/service.py).
      const plan = /^(pro|studio) monthly/.exec(line.note ?? "")?.[1] as PlanName | undefined;
      if (!plan) return { what: "Welcome credits", detail: "Free plan" };
      const capped = /capped at (\d+)/.exec(line.note ?? "")?.[1];
      return {
        what: `Monthly credits, ${PLAN_NAME[plan]}`,
        detail: capped
          ? line.delta === 0
            ? `None added: you were at the ${capped} carry-over limit`
            : `Topped up to the ${capped} carry-over limit`
          : undefined,
      };
    }
    case "generation_reserve":
      return {
        what:
          line.generation_kind === "regenerate"
            ? `Change: ${changeLabel({ kind: "regenerate", entry_stage: line.entry_stage ?? null }).toLowerCase()}`
            : "New song",
      };
    case "generation_refund":
      return { what: "Refund", detail: "The run stopped before it finished" };
    case "training_reserve":
      return { what: "Voice training" };
    case "training_refund":
      return { what: "Refund", detail: "Voice training stopped" };
    default:
      return { what: "Adjustment", detail: line.note ?? undefined };
  }
}

/** A button label that also tells screen readers it leaves for Stripe. */
function ToStripe({ children, opening }: { children: React.ReactNode; opening: boolean }) {
  return (
    <>
      {opening ? "Opening Stripe" : children}
      <span className="sr-only"> (opens Stripe)</span>
      <ArrowSquareOut aria-hidden />
    </>
  );
}

/**
 * Billing as a statement: what you can still make with your balance, where every credit went
 * (each charge names its song), and your member card beside the three plans. Payment and plan
 * changes happen on Stripe; this page only ever shows what Stripe has confirmed.
 */
export function BillingView(props: BillingViewProps) {
  const { billing, loading, error, onReload, costs, afterCheckout } = props;

  return (
    <div className="grid min-h-full grid-cols-[minmax(0,1fr)_minmax(340px,400px)] max-lg:grid-cols-1">
      <div className="min-w-0">
        <PageShell wide className="flex flex-col gap-10">
          <PageHeader title="Billing" subtitle="What you can still make, and where your credits went." />

          <CheckoutNotice state={afterCheckout} onReload={onReload} />

          {error ? (
            <Banner
              tone="error"
              actions={
                <Button size="sm" variant="secondary" onClick={onReload}>
                  Try again
                </Button>
              }
            >
              Couldn’t load your billing.
            </Banner>
          ) : !billing ? (
            loading && <MainSkeleton />
          ) : (
            <>
              <Alerts {...props} billing={billing} />
              <Balance {...props} billing={billing} costs={costs} />
              <Statement lines={billing.recent_ledger} />
            </>
          )}
        </PageShell>
      </div>

      {/* The plan column stays in view while a long statement scrolls past it. */}
      <aside aria-label="Plan" className="border-l border-n7 bg-n8/40 max-lg:border-t max-lg:border-l-0">
        <div className="sticky top-0 max-h-dvh overflow-y-auto px-7 pt-8 pb-12 max-lg:static max-lg:max-h-none max-sm:px-4">
          {billing ? <PlanColumn {...props} billing={billing} /> : loading && <SideSkeleton />}
          <p className="mt-8 text-caption text-n3">Prices in US dollars. Payments and cards are handled by Stripe; OMU never sees your card.</p>
        </div>
      </aside>
    </div>
  );
}

function CheckoutNotice({ state, onReload }: { state: AfterCheckout; onReload: () => void }) {
  if (!state) return null;
  if (state === "cancelled")
    return (
      <Banner>Checkout was cancelled. Nothing was charged.</Banner>
    );
  if (state === "unconfirmed")
    return (
      <Banner
        tone="warn"
        actions={
          <Button size="sm" variant="secondary" onClick={onReload}>
          <ArrowClockwise aria-hidden /> Check again
        </Button>
        }
      >
          Stripe hasn’t confirmed your payment yet. It’s safe: you won’t be charged twice, and this page shows your new plan
          as soon as Stripe confirms.
      </Banner>
    );
  return (
    <Banner>
      {state === "confirming"
        ? "Payment received. Waiting for Stripe to confirm; your plan and credits update in a few seconds."
        : "Payment confirmed. Your new plan and credits are in."}
    </Banner>
  );
}

/** Payment problems and a plan that's ending, with the one action that fixes each. */
function Alerts({ billing, onPortal, redirecting, redirectError }: BillingViewProps & { billing: Billing }) {
  const sub = billing.subscription;
  if (!sub) return null;
  if (sub.status === "past_due") {
    const by = sub.grace_ends_at ? dateTime.format(new Date(sub.grace_ends_at)) : null;
    return (
      <div role="alert" className="flex flex-col gap-3 rounded-2xl border border-alert/70 px-4 py-3.5">
        <p className="flex items-start gap-2.5 text-ui text-n1">
          <WarningCircle aria-hidden className="mt-px size-5 shrink-0 text-alert" />
          <span>
            Your last payment didn’t go through.{" "}
            {by
              ? `Update your card by ${by} to keep ${PLAN_NAME[sub.plan]}. After that your plan moves to Free.`
              : `Update your card to keep ${PLAN_NAME[sub.plan]}.`}{" "}
            You keep your credits either way.
          </span>
        </p>
        <Button onClick={onPortal} disabled={!!redirecting} className="self-start">
          <ToStripe opening={redirecting === "portal"}>Update card</ToStripe>
        </Button>
        {redirectError && <p className="text-ui text-alert">{redirectError}</p>}
      </div>
    );
  }
  if (sub.cancel_at_period_end && sub.current_period_end) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-n5 px-4 py-3.5">
        <p className="text-ui text-n1">
          {PLAN_NAME[sub.plan]} ends on {longDate.format(new Date(sub.current_period_end))}. You keep your credits; no more
          monthly credits after that.
        </p>
        <Button variant="secondary" size="sm" onClick={onPortal} disabled={!!redirecting}>
          <ToStripe opening={redirecting === "portal"}>Keep {PLAN_NAME[sub.plan]}</ToStripe>
        </Button>
      </div>
    );
  }
  return null;
}

/** The balance read as music: what it makes, and how full it is against the carry-over limit. */
function Balance({
  billing,
  costs,
  onCheckout,
  redirecting,
  afterCheckout,
}: BillingViewProps & { billing: Billing; costs: Schemas["CostsOut"] | undefined }) {
  const plan = billing.plans.find((p) => p.plan === billing.plan);
  const pro = billing.plans.find((p) => p.plan === "pro");
  const cap = plan?.rollover_cap ?? 0;
  const songs = costs ? Math.floor(billing.credits / costs.full_generation) : null;
  const fill = cap ? Math.min(billing.credits / cap, 1) : 0;
  const monthly = plan?.monthly_credits ?? 0;
  const changes = costs ? Math.floor(billing.credits / costs.cheap_regeneration) : 0;

  return (
    <section aria-labelledby="balance-heading" className="flex flex-col gap-5 border-b border-n7 pb-9">
      <h2 id="balance-heading" className="max-w-[30ch] font-serif text-title leading-[1.15] font-normal tracking-[-0.01em] text-n1">
        You have <span className="tabular">{billing.credits}</span> {billing.credits === 1 ? "credit" : "credits"}
        {songs !== null && costs && (
          <span className="text-n2">
            {songs > 0
              ? `, enough for ${songs} new ${songs === 1 ? "song" : "songs"}.`
              : changes > 0
                ? `, enough for ${changes} small ${changes === 1 ? "change" : "changes"} to a song.`
                : "."}
          </span>
        )}
      </h2>
      {costs && songs === 0 && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <p className="text-ui text-n1">A new song needs {costs.full_generation}.</p>
          {billing.plan === "free" && pro && afterCheckout !== "confirming" && (
            <Button size="sm" onClick={() => onCheckout("pro")} disabled={!!redirecting}>
              <ToStripe opening={redirecting === "checkout"}>
                Get {pro.monthly_credits} a month with Pro · ${pro.price_usd_month}
              </ToStripe>
            </Button>
          )}
        </div>
      )}
      {costs && (
        <p className="max-w-[62ch] text-ui text-n2">
          A new song costs {costs.full_generation}. A change to a song costs {costs.cheap_regeneration} (a different take, a new
          mix or master) or {costs.full_generation} (new takes or a new arrangement), and you see the price before anything is
          charged. If a run stops, its credits come back.
        </p>
      )}
      {cap > 0 && (
        <div className="flex max-w-[34rem] flex-col gap-2">
          <div
            role="meter"
            aria-label="Credits against the carry-over limit"
            aria-valuemin={0}
            aria-valuemax={cap}
            aria-valuenow={Math.min(billing.credits, cap)}
            aria-valuetext={`${billing.credits} of ${cap}`}
            className="relative h-2 overflow-hidden rounded-full bg-n6"
          >
            <span className="absolute inset-y-0 left-0 bg-n2" style={{ width: `${fill * 100}%` }} />
          </div>
          <p className="tabular text-caption text-n3">
            Unused credits carry over, up to {cap}. Each month adds {monthly}
            {billing.credits + monthly > cap ? `, but only ${Math.max(cap - billing.credits, 0)} fit right now` : ""}.
          </p>
        </div>
      )}
    </section>
  );
}

function Statement({ lines }: { lines: Line[] }) {
  const groups: [label: string, date: string, Line[]][] = [];
  for (const line of lines) {
    const label = dayLabel(line.created_at);
    const last = groups.at(-1);
    if (last && last[0] === label) last[2].push(line);
    else groups.push([label, line.created_at.slice(0, 10), [line]]);
  }
  return (
    <section aria-labelledby="statement-heading" className="flex flex-col gap-4">
      <h2 id="statement-heading" className="text-heading font-semibold text-n1">
        Statement
      </h2>
      {lines.length === 0 ? (
        <p className="text-ui text-n3">Nothing yet. Credits you add and spend show up here, each with its song.</p>
      ) : (
        <div className="flex flex-col gap-6">
          {groups.map(([label, date, items]) => (
            <div key={date + label} className="flex flex-col">
              <h3 className="label border-b border-n7 pb-1.5">
                <time dateTime={date} suppressHydrationWarning>
                  {label}
                </time>
              </h3>
              <ul className="flex flex-col">
                {items.map((line) => {
                  const { what, detail } = describe(line);
                  return (
                    <li
                      key={`${line.created_at}-${line.reason}-${line.generation_id ?? ""}`}
                      className="grid grid-cols-[minmax(0,1fr)_auto] items-baseline gap-x-6 border-b border-n7/70 py-2.5"
                    >
                      <span className="flex min-w-0 flex-col gap-0.5">
                        <span className="text-ui text-n1">
                          {line.song_id && line.song_title ? (
                            <>
                              <Link href={`/songs/${line.song_id}`} className="underline decoration-n4 hover:decoration-n1">
                                {line.song_title}
                              </Link>
                              <span className="text-n2"> · {what}</span>
                            </>
                          ) : (
                            what
                          )}
                        </span>
                        {detail && <span className="text-caption text-n3">{detail}</span>}
                      </span>
                      <span
                        className={cn("tabular text-ui font-semibold", line.delta > 0 ? "text-n1" : line.delta < 0 ? "text-n2" : "text-n3")}
                      >
                        <span className="sr-only">{line.delta >= 0 ? "Added " : "Spent "}</span>
                        {line.delta > 0 ? `+${line.delta}` : line.delta < 0 ? `−${Math.abs(line.delta)}` : "0"}
                      </span>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
          {lines.length >= 50 && <p className="text-caption text-n3">Showing the latest 50 entries.</p>}
        </div>
      )}
    </section>
  );
}

/**
 * The member card: the plan as an OMU member card under the wordmark. Its dues stamp says where
 * payment stands (paid, being confirmed, late, ending) and presses in when a payment is confirmed.
 */
function MemberCard({ billing, afterCheckout, testMode }: { billing: Billing; afterCheckout: AfterCheckout; testMode: boolean }) {
  const sub = billing.subscription;
  const plan = billing.plans.find((p) => p.plan === billing.plan);
  const paid = billing.plan !== "free";
  const stamp: { text: string; tone: "ink" | "faint" | "alert" } | null =
    afterCheckout === "confirming" || afterCheckout === "unconfirmed"
      ? { text: "Confirming", tone: "faint" }
      : sub?.status === "past_due"
        ? { text: "Dues late", tone: "alert" }
        : sub?.cancel_at_period_end
          ? { text: "Ending", tone: "faint" }
          : paid
            ? { text: "Dues paid", tone: "ink" }
            : null;

  return (
    <div className="relative flex flex-col gap-4 overflow-hidden rounded-2xl border border-n5 bg-n7 px-5 pt-4 pb-5">
      <div className="flex items-center gap-3">
        <Wordmark className="text-title" />
        <span className="label text-n2">OMU member card</span>
      </div>
      <div className="flex flex-col gap-1">
        <p className="flex items-baseline gap-2">
          <span className="label text-title leading-none text-n1">
            {PLAN_NAME[billing.plan]}
          </span>
          {plan && plan.price_usd_month > 0 && <span className="tabular text-ui text-n2">${plan.price_usd_month} a month</span>}
        </p>
        <p className="text-ui text-n2">
          {paid && plan ? `${plan.monthly_credits} credits each month.` : `${plan?.one_time_credits ?? 15} credits to start, once. No card needed.`}
        </p>
        {sub && sub.status !== "past_due" && sub.current_period_end && (
          <p className="text-ui text-n3">
            {sub.cancel_at_period_end ? "Ends" : "Renews"} {longDate.format(new Date(sub.current_period_end))}.
          </p>
        )}
      </div>
      {testMode && <p className="border-t border-n6 pt-3 text-caption text-n3">Test mode: no real money moves.</p>}
      {stamp && <DuesStamp {...stamp} />}
    </div>
  );
}

function DuesStamp({ text, tone }: { text: string; tone: "ink" | "faint" | "alert" }) {
  const reduce = useReducedMotion();
  // Press once, live, when the stamp turns to "Dues paid" while the page is open (a payment
  // just confirmed); a card that loads already paid shows the stamp without motion.
  const [previous, setPrevious] = useState(text);
  const [pressed, setPressed] = useState(false);
  if (previous !== text) {
    setPrevious(text);
    setPressed(text === "Dues paid");
  }
  return (
    <motion.span
      initial={false}
      animate={pressed && !reduce ? { scale: [1.18, 1], opacity: [0, 1], rotate: [-11, -6] } : { scale: 1, opacity: 1, rotate: -6 }}
      transition={{ duration: 0.22, ease: [0.23, 1, 0.32, 1] }}
      className={cn(
        "absolute top-4 right-4 rounded-2xl px-2 py-1 label text-small",
        tone === "ink" && "border-[1.5px] border-n1 text-n1 outline outline-1 outline-offset-[-4px] outline-n1/70",
        tone === "faint" && "border border-dashed border-n3 text-n2",
        tone === "alert" && "border-[1.5px] border-alert text-alert",
      )}
    >
      {text}
    </motion.span>
  );
}

function PlanColumn(props: BillingViewProps & { billing: Billing }) {
  const { billing, onCheckout, onPortal, redirecting, redirectError, costs, afterCheckout, testMode } = props;
  const sub = billing.subscription;
  const current = billing.plans.find((p) => p.plan === billing.plan);
  const paid = billing.plan !== "free";
  const pastDue = sub?.status === "past_due";
  const confirming = afterCheckout === "confirming" || afterCheckout === "unconfirmed";
  const per = costs?.full_generation ?? 5;

  return (
    <div className="flex flex-col gap-9">
      <section aria-labelledby="your-plan-heading" className="flex flex-col gap-3">
        <h2 id="your-plan-heading" className="sr-only">
          Your plan
        </h2>
        <MemberCard billing={billing} afterCheckout={afterCheckout} testMode={testMode} />
        {paid && !pastDue && (
          <>
            <Button variant="secondary" onClick={onPortal} disabled={!!redirecting} className="self-start">
              <ToStripe opening={redirecting === "portal"}>Manage billing</ToStripe>
            </Button>
            <p className="text-caption text-n3">Change your card, see invoices, switch plans or cancel, on Stripe.</p>
          </>
        )}
      </section>

      <section aria-labelledby="plans-heading" className="flex flex-col gap-3">
        <h2 id="plans-heading" className="text-ui font-semibold text-n1">
          Plans
        </h2>
        <ul className="flex flex-col border-t border-n6">
          {billing.plans.map((p) => {
            const mine = p.plan === billing.plan;
            const amount = p.monthly_credits || p.one_time_credits;
            const diff = current ? p.monthly_credits - current.monthly_credits : 0;
            return (
              <li key={p.plan} className="flex flex-col gap-2.5 border-b border-n6 py-4">
                <div className="flex items-baseline justify-between gap-3">
                  <p className="flex items-baseline gap-2.5">
                    <span className="font-semibold text-n1">{PLAN_NAME[p.plan]}</span>
                    {mine && (
                      <span className="label rounded-md border border-n2 px-1.5 py-px text-n1">
                        Your plan
                      </span>
                    )}
                  </p>
                  <span className="tabular text-ui text-n1">{p.price_usd_month ? `$${p.price_usd_month} a month` : "$0"}</span>
                </div>
                <p className="tabular text-ui text-n2">
                  {p.monthly_credits
                    ? `${p.monthly_credits} credits a month, about ${Math.floor(amount / per)} new songs. Carries over up to ${p.rollover_cap}.`
                    : `${p.one_time_credits} credits once, about ${Math.floor(amount / per)} new songs.`}
                </p>

                {/* Free -> paid: Stripe Checkout. Disabled while a payment is being confirmed. */}
                {!mine && p.plan !== "free" && !paid && (
                  <div className="flex flex-col gap-1.5">
                    <Button
                      variant={p.plan === "pro" ? "primary" : "secondary"}
                      onClick={() => onCheckout(p.plan as "pro" | "studio")}
                      disabled={!!redirecting || confirming}
                      className="self-start"
                    >
                      <ToStripe opening={redirecting === "checkout"}>Choose {PLAN_NAME[p.plan]}</ToStripe>
                    </Button>
                    <p className="text-caption text-n3">
                      {confirming
                        ? "Waiting for Stripe to confirm your payment."
                        : `Cancel any time; you keep your credits.${testMode ? " Test card: 4242 4242 4242 4242." : ""}`}
                    </p>
                  </div>
                )}

                {/* Paid -> another plan: the Stripe portal, with what changes stated first. */}
                {!mine && paid && !pastDue && (
                  <div className="flex flex-col gap-1.5">
                    <Button variant="secondary" size="sm" onClick={onPortal} disabled={!!redirecting} className="self-start">
                      <ToStripe opening={redirecting === "portal"}>
                        {p.plan === "free" ? "Cancel and move to Free" : `Switch to ${PLAN_NAME[p.plan]}`}
                      </ToStripe>
                    </Button>
                    <p className="text-caption text-n3">
                      {p.plan === "free"
                        ? "No more monthly credits after this period. You keep the credits you have."
                        : diff > 0
                          ? `${credits(diff)} more each month, and ${diff} added right away. Stripe charges the difference for the rest of this month now.`
                          : `${credits(-diff)} fewer each month. Stripe credits the unused difference to your next bill; your credits stay.`}
                    </p>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
        {pastDue && <p className="text-caption text-n3">Fix your card first; plan changes open again once payment goes through.</p>}
        {redirectError && !pastDue && (
          <p role="alert" className="text-ui text-alert">
            {redirectError}
          </p>
        )}
      </section>
    </div>
  );
}

function MainSkeleton() {
  return (
    <div aria-hidden className="flex flex-col gap-5">
      <Skeleton className="h-9 w-3/4" />
      <Skeleton className="h-4 w-2/3" />
      <Skeleton className="h-2 w-1/2 rounded-full" />
      <Skeleton className="mt-6 h-5 w-28" />
      {Array.from({ length: 4 }, (_, i) => (
        <Skeleton key={i} className="h-9 w-full" />
      ))}
    </div>
  );
}

function SideSkeleton() {
  return (
    <div aria-hidden className="flex flex-col gap-4">
      <Skeleton className="h-36 w-full rounded-2xl" />
      {Array.from({ length: 3 }, (_, i) => (
        <Skeleton key={i} className="h-16 w-full" />
      ))}
    </div>
  );
}
