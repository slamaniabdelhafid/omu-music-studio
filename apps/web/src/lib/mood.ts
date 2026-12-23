/**
 * The one mood vocabulary used everywhere (pad, brief, library). Corner feelings lead; the axis
 * words (dark/bright, calm/intense) take over only when the mood sits on an axis. One set of
 * thresholds, shared with the API's describe_mood (|v| < 0.2 neutral, |v| > 0.7 "very").
 */

export const NEUTRAL = 0.2;
export const STRONG = 0.7;

export type Corner = "Tense" | "Euphoric" | "Melancholy" | "Serene";

export const CORNERS: { name: Corner; valence: 1 | -1; energy: 1 | -1 }[] = [
  { name: "Tense", valence: -1, energy: 1 },
  { name: "Euphoric", valence: 1, energy: 1 },
  { name: "Melancholy", valence: -1, energy: -1 },
  { name: "Serene", valence: 1, energy: -1 },
];

const isNeutral = (v: number) => Math.abs(v) < NEUTRAL;
const strength = (v: number) => (Math.abs(v) > STRONG ? "very " : "");

/** The corner the dot is in, or null when either axis is neutral. */
export function cornerOf(valence: number, energy: number): Corner | null {
  if (isNeutral(valence) || isNeutral(energy)) return null;
  return CORNERS.find((c) => Math.sign(valence) === c.valence && Math.sign(energy) === c.energy)!.name;
}

/** "melancholy", "very euphoric", "bright", "calm", or "balanced" (lower case, for sentences). */
export function feeling(valence: number, energy: number): string {
  const corner = cornerOf(valence, energy);
  if (corner) {
    // "very" when the dot is far from the centre (distance normalised to 0..1).
    const far = Math.hypot(valence, energy) / Math.SQRT2 > STRONG;
    return `${far ? "very " : ""}${corner.toLowerCase()}`;
  }
  if (!isNeutral(valence)) return `${strength(valence)}${valence > 0 ? "bright" : "dark"}`;
  if (!isNeutral(energy)) return `${strength(energy)}${energy > 0 ? "intense" : "calm"}`;
  return "balanced";
}

/** "acoustic", "mostly electronic", or null when it's an even mix. */
export function textureWord(texture: number): string | null {
  if (isNeutral(texture)) return null;
  return `${Math.abs(texture) > STRONG ? "" : "mostly "}${texture > 0 ? "electronic" : "acoustic"}`;
}

/** Screen-reader text for each axis slider: the side it leans to, as a step out of 10. */
export function axisText(v: number, low: string, high: string): string {
  const steps = Math.round(((v + 1) / 2) * 10);
  if (isNeutral(v)) return `Middle, ${steps} of 10`;
  return `${v > 0 ? high : low}, ${steps} of 10`;
}

/** Tags are words, not sentences: trim, drop trailing punctuation, cap length. */
export function cleanTag(raw: string): string {
  return raw.trim().replace(/[.,;:!?]+$/, "").trim().slice(0, 40);
}
