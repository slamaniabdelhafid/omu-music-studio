"use client";

import { CaretDown, Microphone, WarningCircle } from "@phosphor-icons/react";
import { useState } from "react";
import { cn } from "cn";
import { usePlayer, type Track } from "@/components/player/player-provider";
import { clock } from "@/components/song/audio-player";
import { Button } from "@/components/ui/button";
import type { Schemas } from "@/lib/api/client";
import type { CrewRole, StampState } from "@/lib/crew";
import { plainPlan } from "@/lib/revise";

type Version = Schemas["VersionDetailOut"];
type Section = NonNullable<Version["plan"]>["sections"][number];

function energyWord(e: number): string {
  return e < 0.35 ? "low" : e < 0.7 ? "medium" : "high";
}

function lufs(n: number): string {
  return `${n < 0 ? "−" : ""}${Math.abs(n).toFixed(1)} LUFS`;
}

const sentence = (t: string) => t.charAt(0).toUpperCase() + t.slice(1) + ".";

/**
 * The plan behind a version, plain words first: the arrangement as a lane you can play from
 * (each section as wide as it is long and as tall as its energy), then each crew member's note.
 * Tempo, key, metre and loudness numbers are one click away under "Details".
 */
export function Plan({
  version,
  track,
  duration,
  crew,
}: {
  version: Version;
  /** This version's mastered audio, played from a section when one is clicked. */
  track: Track | null;
  duration: number | null | undefined;
  crew: Record<CrewRole, StampState>;
}) {
  const [details, setDetails] = useState(false);
  const { plan, brief, mix, master } = version;
  if (!plan && !brief) return null;
  const planned = plan?.sections.reduce((t, s) => t + s.duration_s, 0) ?? 0;

  const notes: [role: CrewRole, text: string][] = [];
  if (brief) {
    notes.push([
      "Director",
      [brief.genre, brief.moods.join(", "), brief.vocal_style ? `${brief.vocal_style} vocal` : "instrumental"]
        .filter(Boolean)
        .map(sentence)
        .join(" "),
    ]);
  }
  if (plan?.notes) notes.push(["Arranger", plan.notes]);
  if (mix?.notes) notes.push(["Mixer", mix.notes]);
  if (master) notes.push(["Mastering", ["Set to the loudness streaming services expect.", master.notes].filter(Boolean).join(" ")]);

  return (
    <section aria-labelledby="plan-heading" className="flex flex-col gap-5">
      <header className="flex flex-col gap-1">
        <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
          <h2 id="plan-heading" className="text-heading font-semibold text-n1">
            The plan
          </h2>
          {plan && (
            <Button
              variant="ghost"
              size="xs"
              onClick={() => setDetails(!details)}
              aria-expanded={details}
              aria-controls="plan-details"
              className="-mr-2 text-n2"
            >
              Details
              <CaretDown aria-hidden className={cn("size-3", details && "rotate-180")} />
            </Button>
          )}
        </div>
        {plan && <p className="text-ui text-n2">{plainPlan(plan.bpm, plan.key, duration ?? planned)}.</p>}
        {version.voice_failed && (
          // Asked for the owner's voice, kept the AI vocal (D-172): say so, never the disclosure.
          // Same quiet box as the disclosure, in the alert colour (D-192).
          <p role="note" data-voice-note className="flex items-start gap-2 rounded-lg border border-alert/40 bg-surface-2 px-3 py-2 text-ui text-alert">
            <WarningCircle aria-hidden weight="bold" className="mt-0.5 size-4 shrink-0" />
            <span>
              Not in your voice: {version.voice_failed}. This version has the AI vocal. Ask for a new
              version to try again.
            </span>
          </p>
        )}
        {version.voice && (
          // The owner's disclosure (D-162): always shown when the vocal was converted.
          // A quiet bordered note in full cream, so it is never lost among the plan lines (D-192).
          <p role="note" data-voice-note className="flex items-start gap-2 rounded-lg border border-n6 bg-surface-2 px-3 py-2 text-ui text-n1">
            <Microphone aria-hidden weight="bold" className="mt-0.5 size-4 shrink-0 text-n2" />
            <span>{version.voice.disclosure}</span>
          </p>
        )}
        {plan && details && (
          <p id="plan-details" className="tabular text-ui text-n2">
            {plan.bpm} bpm <Dot /> {plan.key} <Dot /> {plan.time_signature}
            {master && (
              <>
                {" "}
                <Dot /> master{" "}
                {master.measured_lufs != null
                  ? `${lufs(master.measured_lufs)} (aimed for ${lufs(master.target_lufs)})`
                  : `aimed for ${lufs(master.target_lufs)}`}
              </>
            )}
          </p>
        )}
      </header>

      {plan && <Lane sections={plan.sections} planned={planned} track={track} duration={duration} />}

      {notes.length > 0 && (
        <dl className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-6 gap-y-3 border-t border-n7 pt-5">
          {notes.map(([role, text]) => (
            <div key={role} className="contents">
              <dt className="flex flex-col gap-0.5 pt-px">
                <span className="label text-n2">{role}</span>
                {crew[role] === "kept" && <span className="text-caption text-n3">kept from before</span>}
              </dt>
              <dd className={cn("max-w-[62ch] text-ui", crew[role] === "kept" ? "text-n2" : "text-n1")}>{text}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

function Dot() {
  return (
    <span aria-hidden className="px-1 text-n3">
      ·
    </span>
  );
}

/**
 * The arrangement lane. Each section is a button that plays the version from there; the
 * readout below names the section under the pointer or focus. The playhead rests at the start
 * and runs across while this version plays. Planned lengths are scaled to the real recording.
 */
function Lane({
  sections,
  planned,
  track,
  duration,
}: {
  sections: Section[];
  planned: number;
  track: Track | null;
  duration: number | null | undefined;
}) {
  const player = usePlayer();
  const [hover, setHover] = useState<number | null>(null);
  const current = !!track && player.isCurrent(track.id);
  const real = (current && player.duration) || duration || planned;
  const at = current && real ? Math.min(player.time / real, 1) : 0;
  const starts = sections.map((_, i) => sections.slice(0, i).reduce((t, x) => t + x.duration_s, 0));
  const startOf = (i: number) => (starts[i] / planned) * real;
  const playingIndex = current ? starts.findLastIndex((st) => st / planned <= at) : -1;
  const shown = hover ?? (playingIndex >= 0 ? playingIndex : null);

  return (
    <div className="flex flex-col gap-2">
      <ol aria-label="Sections. Choose one to play from there." className="relative flex h-24 items-stretch gap-[3px]">
        {sections.map((s, i) => {
          const wide = s.duration_s / planned > 0.055;
          const strong = s.kind === "chorus" || s.kind === "drop";
          return (
            <li key={i} className="flex min-w-0" style={{ flexGrow: s.duration_s, flexBasis: 0 }}>
              <button
                type="button"
                disabled={!track}
                onClick={() => track && player.load(track, startOf(i), true)}
                onPointerEnter={() => setHover(i)}
                onPointerLeave={() => setHover(null)}
                onFocus={() => setHover(i)}
                onBlur={() => setHover(null)}
                aria-label={`${s.name}, from ${clock(startOf(i))}, ${energyWord(s.energy)} energy. Play from here`}
                className="group flex w-full min-w-0 flex-col justify-end"
              >
                <span aria-hidden className="flex min-h-0 w-full flex-1 items-end">
                  <span
                    className={cn(
                      "block w-full border-t-2 transition-[background-color] duration-150",
                      strong ? "border-n2 bg-n5" : "border-n3 bg-n6",
                      track && "group-hover:bg-n4",
                    )}
                    style={{ height: `${22 + s.energy * 78}%` }}
                  />
                </span>
                <span aria-hidden className="mt-1.5 block h-4 w-full truncate text-left text-caption leading-4 text-n2">
                  {wide ? s.name : ""}
                </span>
              </button>
            </li>
          );
        })}
        <span
          aria-hidden
          className={cn("pointer-events-none absolute top-0 bottom-[22px] w-px", current ? "bg-n1" : "bg-n3")}
          style={{ left: `${at * 100}%` }}
        />
      </ol>
      <p aria-hidden className="tabular flex h-4 justify-between gap-4 text-caption text-n3">
        <span className="truncate">
          {shown != null ? (
            <>
              <span className="text-n1">{sections[shown].name}</span> · {clock(startOf(shown))} ·{" "}
              {energyWord(sections[shown].energy)} energy
            </>
          ) : track ? (
            "Choose a section to play from there."
          ) : null}
        </span>
        <span>{clock(real)}</span>
      </p>
    </div>
  );
}
