"use client";

import { ArrowClockwise } from "@phosphor-icons/react";
import { CrewStamps } from "@/components/song/crew-stamps";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import type { Schemas } from "@/lib/api/client";
import { CREW, retryPlan, roleForStage, roleStates } from "@/lib/crew";
import { PERSONAL_MODE } from "@/lib/modes";

// Nothing is charged in personal mode (D-040), so nothing is refunded.
const REFUNDED = PERSONAL_MODE ? "" : " Your credits were refunded.";

type Generation = Schemas["GenerationDetailOut"];

const DOES = Object.fromEntries(CREW.map((m) => [m.role, m.does])) as Record<string, string>;
const WAITING = Object.fromEntries(CREW.map((m) => [m.role, "waiting"])) as ReturnType<typeof roleStates>;

export function isActive(g: Pick<Generation, "status"> | undefined): boolean {
  return !!g && (g.status === "queued" || g.status === "running");
}

/**
 * The latest run on a song, told by the crew stamps: running (who's working now), how the
 * current version was made, or where it stopped (with a priced "Try again").
 */
export function RunStatus({
  generation,
  costs,
  heading,
  level: Heading = "h2",
  onRetry,
  retrying = false,
  retryError,
}: {
  generation: Generation | undefined;
  costs: Schemas["CostsOut"] | undefined;
  heading: string;
  level?: "h2" | "h3";
  onRetry: () => void;
  retrying?: boolean;
  retryError?: string | null;
}) {
  const running = isActive(generation);
  const failed = generation?.status === "failed";
  const states = generation ? roleStates(generation.stages, generation.current_stage, generation.status) : WAITING;
  const workingRole = generation?.current_stage ? roleForStage(generation.current_stage) : undefined;
  const retry = failed && costs ? retryPlan(generation.stages, generation.entry_stage, costs) : null;

  return (
    <section aria-labelledby="crew-heading" className="flex flex-col gap-3">
      <Heading id="crew-heading" className="text-ui font-semibold text-n1">
        {heading}
      </Heading>
      <CrewStamps states={states} />

      {running && (
        <p className="text-ui text-n2">
          {workingRole ? (
            <>
              <span className="font-semibold text-n1">{workingRole}</span> is working now: {DOES[workingRole].toLowerCase()}.
            </>
          ) : (
            "Your crew will start shortly."
          )}{" "}
          <span className="text-n3">A run usually takes a few minutes. You can leave this page; the crew keeps working.</span>
        </p>
      )}

      {failed && (
        <div className="flex flex-col gap-3">
          <Banner tone="error">
            {retry?.role
              ? `The ${retry.role.toLowerCase()} couldn’t finish.${REFUNDED}`
              : `The run stopped before it finished.${REFUNDED}`}
          </Banner>
          {retry && (
            <Button onClick={onRetry} disabled={retrying} className="self-start">
              <ArrowClockwise aria-hidden weight="bold" />
              {retrying ? "Starting again" : "Try again"}
              {!PERSONAL_MODE && (
                <span className="tabular border-l border-current/35 pl-2.5 font-normal">
                  {retry.credits} credit{retry.credits === 1 ? "" : "s"}
                </span>
              )}
            </Button>
          )}
          {retryError && <Banner tone="error" compact className="rounded-lg">{retryError}</Banner>}
        </div>
      )}
    </section>
  );
}
