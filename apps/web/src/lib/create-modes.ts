/**
 * The Create screen's three "free" switches (D-148 to D-150). All off by default: then the form
 * works exactly as before. The words here are what the owner reads, so they stay plain.
 */

export type ModeDraft = {
  prompt: string;
  lyrics: string;
  references: number;
  autoMood: boolean;
  autoLength: boolean;
  inspire: boolean;
};

export const INSPIRE_WARNING =
  "Reference songs are often commercial songs. Songs made from them must stay private: do not publish or share them.";

/** The first thing the form still needs before it can be sent, or null. */
export function missingField(d: ModeDraft): "prompt" | "lyrics" | "reference" | null {
  if (!d.inspire) return d.prompt.trim() ? null : "prompt";
  if (!d.lyrics.trim()) return "lyrics";
  if (d.references < 1) return "reference";
  return null;
}

/** One short sentence per switch that is on: what the music model gets instead. */
export function modeNotes(d: ModeDraft): string[] {
  const notes: string[] = [];
  if (d.autoMood) {
    notes.push("Auto mood: the mood pad is not used, and the music model gets a short, free description.");
  }
  if (d.autoLength) {
    notes.push("Auto length: the length comes from your lyrics and sections, not from the slider. At most 4 minutes.");
  }
  if (d.inspire) {
    notes.push("Inspire: the style comes from your reference songs. The description is optional.");
  }
  return notes;
}
