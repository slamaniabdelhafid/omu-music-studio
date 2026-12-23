import type { Schemas } from "@/lib/api/client";
import { ApiError } from "@/lib/api/client";

type Stage = Schemas["Stage"];

/** What a revision entering at this stage will do, in the musician's words (shown with its price). */
export const REVISION_PLAN: Partial<Record<Stage, string>> = {
  direction: "The Director rethinks the direction, and the whole crew works from there.",
  blueprint: "The Arranger re-plans the song, then the session crew records new takes.",
  generation: "The session crew records new takes on the same plan.",
  critic: "The Critic listens again and may pick a different take. Nothing is re-recorded.",
  selection: "The Critic picks a different take. Nothing is re-recorded.",
  mixing: "The Mixer remixes the take you have now.",
  mastering: "Mastering redoes the final sound. The mix stays the same.",
};

/** A short label for what changed in a version. */
export function changeLabel(v: Pick<Schemas["VersionOut"], "kind" | "entry_stage">): string {
  if (v.kind !== "regenerate") return "First version";
  switch (v.entry_stage) {
    case "direction":
    case "reference_analysis":
    case "sample_analysis":
      return "New direction";
    case "blueprint":
      return "New arrangement";
    case "generation":
      return "New takes";
    case "critic":
    case "selection":
      return "Different take";
    case "mixing":
      return "New mix";
    case "mastering":
      return "New master";
    default:
      return "Revision";
  }
}

/** The critic's scoring dimensions, in the order and words the screen uses. */
export const SCORE_LABELS: [key: string, label: string][] = [
  ["mood_adherence", "Mood"],
  ["genre_adherence", "Style"],
  ["structural_coherence", "Structure"],
  ["reference_adherence", "References"],
  ["vocal_quality", "Vocals"],
];

export function takeNumber(index: number): number {
  return index + 1;
}

export function score(n: number | null | undefined): string {
  return n == null ? "–" : n.toFixed(1);
}

/**
 * Crew notes written before the wording changed (D-036) used pipeline words and counted takes
 * from 0. Tidy them for display so old songs read like new ones.
 */
export function tidyCrewNote(text: string): string {
  return text
    .replace(/\s*\(re-running from [a-z_]+\)\s*$/, "")
    .replace(/Picked take (\d+) of (\d+) \((top_score|user_choice|next_best)\)\./, (_m, i: string, n: string, why: string) => {
      const take = Number(i) + 1;
      if (why === "user_choice") return `Using take ${take}, as you asked.`;
      if (why === "next_best") return `Swapped to take ${take}, the critic's next favourite.`;
      return `The critic picked take ${take} of ${n}.`;
    })
    // Older notes repeated genre, tempo and key on every version; the plan shows those once.
    .replace(/^Version (\d+) (?:is )?ready:[^.]*\./, "Version $1 is ready.");
}

/** Plain words for a failed revision request. */
export function reviseError(error: unknown, cost?: number): string {
  if (error instanceof ApiError) {
    if (error.status === 402) {
      const body = error.body as { detail?: { needed?: number; balance?: number } } | null;
      const need = body?.detail?.needed ?? cost;
      const have = body?.detail?.balance;
      return need != null && have != null
        ? `This needs ${need} credits and you have ${have}.`
        : "You don’t have enough credits for this.";
    }
    if (error.status === 409) return "The crew is already working on this song. Try again when they’re done.";
    if (error.status === 422) return `That request needs a fix: ${error.message}`;
    return error.message;
  }
  return "Couldn’t reach the crew. Check your connection and try again.";
}

/** Plain words for the plan: "Mid-tempo, minor key, about 3½ minutes". Numbers live in Details. */
export function plainPlan(bpm: number, key: string, seconds: number): string {
  const tempo = bpm < 80 ? "Slow" : bpm < 108 ? "Mid-tempo" : bpm < 132 ? "Upbeat" : "Fast";
  const minor = /minor|^[A-G][#b♯♭]?m(in)?$/i.test(key.trim());
  return `${tempo}, ${minor ? "minor" : "major"} key, ${aboutLength(seconds)}`;
}

export function aboutLength(seconds: number): string {
  if (seconds < 60) return "under a minute";
  const halves = Math.round(seconds / 30);
  const whole = Math.floor(halves / 2);
  const half = halves % 2 === 1;
  if (whole === 0) return "about half a minute";
  return `about ${whole}${half ? "½" : ""} minute${whole === 1 && !half ? "" : "s"}`;
}
