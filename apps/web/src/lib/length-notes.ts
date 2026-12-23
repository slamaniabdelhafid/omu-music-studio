import { lengthPhrase } from "@/lib/brief";

/** Above this, warn that ACE-Step's long songs can repeat themselves (D-142). */
export const LONG_SONG_S = 240;

const CLOCK = /\b(\d{1,2}):([0-5]\d)\b(?!\s*(?:am|pm))/i;
const MINUTES = /\b(\d+(?:\.\d+)?)\s*-?\s*(?:minutes?|mins?)\b/i;
const SECONDS = /\b(\d{1,3})\s*-?\s*(?:seconds?|secs?|s)\b/i;

/** A song length written in the description ("about 100 seconds", "1:40", "2 minutes"), in seconds. */
export function durationInText(text: string): number | null {
  const clock = CLOCK.exec(text);
  if (clock) return Number(clock[1]) * 60 + Number(clock[2]);
  const minutes = MINUTES.exec(text);
  if (minutes) return Math.round(Number(minutes[1]) * 60);
  const seconds = SECONDS.exec(text);
  if (seconds) return Number(seconds[1]);
  return null;
}

/**
 * Short notes under the Length slider. The slider decides the length: the arranger's plan is
 * rescaled to it whatever the description says (pipeline/rules.py rescale_durations).
 */
export function lengthNotes(prompt: string, durationS: number): string[] {
  const notes: string[] = [];
  if (durationS > LONG_SONG_S) {
    notes.push("Songs over 4 minutes can repeat themselves. A shorter length usually holds together better.");
  }
  const asked = durationInText(prompt);
  if (asked !== null && Math.abs(asked - durationS) > Math.max(10, durationS * 0.1)) {
    notes.push(
      `Your description mentions ${lengthPhrase(asked)}, but the Length slider (${lengthPhrase(durationS)}) sets the length.`,
    );
  }
  return notes;
}
