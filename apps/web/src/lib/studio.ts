import { ApiError, type Schemas } from "@/lib/api/client";
import { clock } from "@/components/song/audio-player";

type Edits = Schemas["EditsOut"];
type Section = Schemas["SectionOut"];
type Op = Record<string, unknown>;

/** The Studio's lanes. Until stems exist a version has one: the whole mix (D-077). */
export const TRACK_LABELS: Record<string, string> = {
  mix: "Mix",
  vocal_guide: "AI vocal",
  vocal_user: "My vocal",
  drums: "Drums",
  bass: "Bass",
  other: "Other",
  sample: "Sample",
  fx: "FX",
};

export const trackLabel = (track: string) => TRACK_LABELS[track] ?? track;

/** A small seeded generator, so the same version always draws the same placeholder waveform. */
function seeded(seed: string): () => number {
  let h = 2166136261;
  for (let i = 0; i < seed.length; i++) h = Math.imul(h ^ seed.charCodeAt(i), 16777619);
  return () => {
    h = Math.imul(h ^ (h >>> 15), 2246822507);
    h = Math.imul(h ^ (h >>> 13), 3266489909);
    return ((h ^= h >>> 16) >>> 0) / 4294967296;
  };
}

/**
 * Placeholder peaks for the waveform until the peaks endpoint exists (studio-ui-plan §6):
 * deterministic per version, louder where the plan's sections have more energy. They show the
 * song's shape from its plan, not its real audio, and the timeline says so.
 */
export function mockPeaks(seed: string, duration: number, sections: Section[] = [], count = 1200): number[] {
  const rand = seeded(seed);
  const marks = sectionMarks(sections, duration);
  const peaks: number[] = [];
  for (let i = 0; i < count; i++) {
    const t = ((i + 0.5) / count) * duration;
    const energy = marks.find((m) => t >= m.start && t < m.end)?.energy ?? 0.6;
    const beat = 0.75 + 0.25 * Math.abs(Math.sin(i * 0.9));
    const amp = Math.min(1, (0.25 + 0.6 * energy) * beat * (0.7 + 0.3 * rand()));
    peaks.push(i % 2 ? -amp : amp);
  }
  return peaks;
}

export type SectionMark = { name: string; kind: string; start: number; end: number; energy: number };

/** The plan's sections laid over the real length (the master can differ a little from the plan). */
export function sectionMarks(sections: Section[], duration: number): SectionMark[] {
  const planned = sections.reduce((sum, s) => sum + s.duration_s, 0);
  if (!planned || !duration) return [];
  const scale = duration / planned;
  let at = 0;
  return sections.map((s) => {
    const start = at;
    at += s.duration_s * scale;
    return { name: s.name, kind: s.kind, start, end: at, energy: s.energy };
  });
}

/** Ops in the edit list that are still applied (not undone), each with its batch. */
export function activeOps(edits: Edits | undefined): { batchId: string; op: Op }[] {
  return (edits?.batches ?? []).filter((b) => !b.undone).flatMap((b) => b.ops.map((op) => ({ batchId: b.id, op })));
}

export type EffectRegion = { id: string; track: string; start: number; end: number; label: string };

/** Edits over a time range, drawn as labelled bands on their lane. */
export function effectRegions(edits: Edits | undefined): EffectRegion[] {
  return activeOps(edits).flatMap(({ batchId, op }, i) => {
    const range = op.range as { start_s: number; end_s: number } | null | undefined;
    if (!range) return [];
    return [{ id: `${batchId}-${i}`, track: String(op.track), start: range.start_s, end: range.end_s, label: opName(op) }];
  });
}

const pct = (x: unknown) => `${Math.round(Number(x) * 100)} %`;
const signed = (x: unknown, unit: string) => `${Number(x) > 0 ? "+" : ""}${Number(x)} ${unit}`;

function opName(op: Op): string {
  switch (op.op) {
    case "set_gain":
      return `Level ${signed(op.db, "dB")}`;
    case "set_pan":
      return Number(op.pan) === 0 ? "Pan centre" : `Pan ${Math.abs(Number(op.pan) * 100)} % ${Number(op.pan) < 0 ? "left" : "right"}`;
    case "mute":
      return op.muted === false ? "Unmuted" : "Muted";
    case "solo":
      return op.soloed === false ? "Solo off" : "Solo";
    case "eq":
      return "EQ";
    case "compress":
      return `Compression ${Number(op.ratio)}:1`;
    case "add_effect": {
      const name = String(op.effect);
      return `${name[0].toUpperCase()}${name.slice(1)} ${pct(op.mix ?? 0.25)} wet`;
    }
    case "filter":
      return `${op.kind === "highpass" ? "High-pass" : "Low-pass"} ${Number(op.freq_hz)} Hz`;
    case "pitch_shift":
      return `Pitch ${signed(op.semitones, "semitones")}`;
    case "time_stretch":
      return `Speed ×${Number(op.ratio)}`;
    case "automation_point":
      return `Automation point (${String(op.param)})`;
    default:
      return String(op.op).replaceAll("_", " ");
  }
}

/** One op in plain words: "Reverb 30 % wet on Mix, 1:20–1:30". */
export function describeOp(op: Op): string {
  const range = op.range as { start_s: number; end_s: number } | null | undefined;
  const where = range ? `, ${clock(range.start_s)}–${clock(range.end_s)}` : "";
  return `${opName(op)} on ${trackLabel(String(op.track))}${where}`;
}

export const DECISION_LABELS: Record<string, string> = {
  mix_edit: "Mix change",
  creative_edit: "New audio",
  both: "Both",
  clarify: "Question",
};

/** Why a new-audio change can't start: only when a rented GPU is set up and not running (D-082). */
export function gpuBlock(status: string | undefined): string | null {
  if (status === "stopped") return "The rented GPU is stopped, so new audio can’t be made right now.";
  if (status === "unknown") return "OMU can’t tell whether the rented GPU is running, so new audio waits.";
  return null;
}

/**
 * A chat request that failed, in words. Unlike a revision (reviseError), a 409 here means the
 * song has nothing to edit yet, so the API's own reason is shown as it is.
 */
export function chatError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status >= 500) return "The crew couldn’t answer just now. Nothing was changed. Try again.";
    return error.message;
  }
  return "Couldn’t reach the crew. Check your connection and try again.";
}

/**
 * Where to play a voice take for a given mix time (D-099). The check's offset is positive when
 * the take starts late, so the take's audio for mix time t is at t + offset.
 */
export function takeTime(mixTime: number, offsetMs: number | null | undefined): number {
  return Math.max(0, mixTime + (offsetMs ?? 0) / 1000);
}

/** Re-align the take when it has drifted more than this from where it should be (seconds). */
export const RESYNC_S = 0.08;

export function needsResync(actual: number, expected: number): boolean {
  return Math.abs(actual - expected) > RESYNC_S;
}
