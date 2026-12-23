"use client";

import { CircleNotch } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useState } from "react";
import { cn } from "cn";
import { CREW, type CrewRole, type StampState } from "@/lib/crew";

const LABEL: Record<StampState, string> = {
  waiting: "Waiting",
  working: "Working",
  stamped: "Done",
  kept: "Kept",
  stopped: "Stopped",
};

// A slight, fixed tilt per role, so a full card reads hand-stamped rather than printed.
const TILT = [-2.5, 1.5, -1, 2.5, -2, 1];

/**
 * The signature move (direction contract): each crew role stamps the song when its stage
 * finishes. A stamp presses down once, live, when it changes to "stamped"; stamps already done
 * on load appear without motion. Stamps are marks, not controls (no pointer, no hover state).
 */
export function CrewStamps({ states, compact = false }: { states: Record<CrewRole, StampState>; compact?: boolean }) {
  // Announce completions to screen readers ("previous value in state" pattern).
  const [previous, setPrevious] = useState(states);
  const [announcement, setAnnouncement] = useState("");
  if (previous !== states) {
    const finished = CREW.filter((m) => previous[m.role] !== "stamped" && states[m.role] === "stamped");
    setPrevious(states);
    if (finished.length) setAnnouncement(`${finished.map((m) => m.role).join(" and ")} done.`);
  }

  return (
    <>
      <ol
        aria-label="Crew progress"
        className={cn("grid cursor-default", compact ? "grid-cols-3 gap-2 min-[1680px]:grid-cols-6" : "grid-cols-3 gap-x-2.5 gap-y-3.5")}
      >
        {CREW.map((member, i) => (
          <Stamp
            key={member.role}
            role={member.role}
            does={member.does}
            state={states[member.role]}
            tilt={compact ? TILT[i] * 0.6 : TILT[i]}
            compact={compact}
          />
        ))}
      </ol>
      <p aria-live="polite" className="sr-only">
        {announcement}
      </p>
    </>
  );
}

function Stamp({
  role,
  does,
  state,
  tilt,
  compact,
}: {
  role: CrewRole;
  does: string;
  state: StampState;
  tilt: number;
  compact: boolean;
}) {
  const reduce = useReducedMotion();
  const [previous, setPrevious] = useState(state);
  const [pressedLive, setPressedLive] = useState(false);
  if (state !== previous) {
    setPrevious(state);
    setPressedLive(state === "stamped");
  }

  const inked = state === "stamped" || state === "kept";
  const rotate = inked ? tilt : 0;

  return (
    <li className="list-none">
      <span className="sr-only">
        {role} ({does}): {LABEL[state]}
      </span>
      <motion.div
        aria-hidden
        initial={false}
        animate={
          pressedLive && !reduce
            ? { scale: [1.16, 1], opacity: [0, 1], rotate: [tilt - 5, rotate] }
            : { scale: 1, opacity: 1, rotate }
        }
        transition={{ duration: 0.22, ease: [0.23, 1, 0.32, 1] }}
        className={cn(
          // D-046: a rounded glass stamp on a dark fill (legible over the auth pages' video too);
          // the double ring of a fresh stamp and the press animation carry over from Union Card.
          "relative flex flex-col items-center justify-center gap-1.5 rounded-2xl bg-black/55 px-2 text-center backdrop-blur-md",
          compact ? "h-[50px]" : "h-[68px]",
          state === "waiting" && "border border-dashed border-n5 text-n3",
          state === "working" && "border-[1.5px] border-n2 bg-n7 text-n1",
          state === "stamped" && "border-[1.5px] border-n1 text-n1 outline outline-1 outline-offset-[-6px] outline-n1/45",
          // Kept = carried over from the version before: one faint ring, not the double ring of new work.
          state === "kept" && "border border-n4 text-n2",
          state === "stopped" && "border-[1.5px] border-alert text-alert",
        )}
      >
        <span className="label text-current leading-none whitespace-nowrap">
          {role}
        </span>
        <span className={cn("flex items-center gap-1 leading-none", compact ? "text-micro" : "text-caption")}>
          {state === "working" && <CircleNotch aria-hidden className="size-3 motion-safe:animate-spin" />}
          {LABEL[state]}
        </span>
      </motion.div>
    </li>
  );
}

const STRIP_CLASS: Record<StampState, string> = {
  stamped: "bg-n1",
  kept: "bg-n2/55",
  working: "border-[1.5px] border-n1 bg-transparent",
  waiting: "bg-n6",
  stopped: "bg-alert",
};

/** Compact crew strip for list rows: six marks, one per role, plus a spoken summary. */
export function CrewStrip({ states }: { states: Record<CrewRole, StampState> }) {
  const done = CREW.filter((m) => states[m.role] === "stamped" || states[m.role] === "kept").length;
  const working = CREW.find((m) => states[m.role] === "working");
  const stopped = CREW.find((m) => states[m.role] === "stopped");
  const summary = stopped
    ? `Crew: stopped at ${stopped.role}`
    : `Crew: ${done} of ${CREW.length} done${working ? `, ${working.role} working` : ""}`;
  return (
    <span className="flex items-center gap-[3px]" role="img" aria-label={summary}>
      {CREW.map((m) => (
        <span key={m.role} className={cn("h-3.5 w-[7px] rounded-[1px]", STRIP_CLASS[states[m.role]])} />
      ))}
    </span>
  );
}
