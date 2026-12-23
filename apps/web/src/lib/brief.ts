import { clock } from "@/components/song/audio-player";
import type { CrewRole } from "@/lib/crew";
import { feeling, textureWord } from "@/lib/mood";

export type BriefInput = {
  prompt: string;
  lyrics: string;
  valence: number;
  energy: number;
  texture: number;
  tags: string[];
  durationS: number;
  referenceCount: number;
  hasSample: boolean;
  takes: number;
  /** Auto mood: the pad and texture aren't sent, so the card doesn't name them. */
  autoMood?: boolean;
  /** Auto length: the plan picks the length (at most 4 min). */
  autoLength?: boolean;
};

/** "An intense", "An acoustic", but "A euphoric": "eu" is said with a "y" sound. */
export const article = (word: string) => (/^[aeiou]/i.test(word) && !/^eu/i.test(word) ? "An" : "A");

/** "about 2:30" for songs over a minute, "about 45 seconds" under, so it never reads as a clock time. */
export function lengthPhrase(seconds: number): string {
  return seconds < 60 ? `about ${seconds} seconds` : `about ${clock(seconds)}`;
}

/**
 * The live read-back on Create Song, in the shared mood vocabulary. Claims only what the
 * pipeline does (with no lyrics the arranger is told not to invent words; the take count comes
 * from the API).
 */
export function readBack(b: BriefInput): {
  headline: string;
  crew: Record<CrewRole, string>;
} {
  const mood = feeling(b.valence, b.energy);
  const texture = textureWord(b.texture);
  const words = (b.autoMood ? [] : [mood === "balanced" ? null : mood, texture]).filter(Boolean) as string[];
  const length = b.autoLength ? "a length the plan picks (at most 4 min)" : lengthPhrase(b.durationS);
  const lead = words.length ? `${article(words[0])} ${words.join(", ")} song` : "A song";
  const headline = b.autoLength ? `${lead}, ${length}.` : `${lead}, ${length} long.`;

  const fromDirector = [
    b.tags.length ? `the feeling (${b.tags.join(", ")})` : null,
    b.referenceCount ? (b.referenceCount === 1 ? "your reference" : `your ${b.referenceCount} references`) : null,
    b.hasSample ? "your sample" : null,
  ].filter(Boolean);
  return {
    headline,
    crew: {
      Director: `Reads your idea${fromDirector.length ? `, ${fromDirector.join(", ")}` : b.autoMood ? "" : " and the mood"}.`,
      Arranger: `Plans the sections, ${length}${b.lyrics.trim() ? ", around your lyrics" : ", no lyrics"}.`,
      "Session crew": `Records ${b.takes} ${b.takes === 1 ? "take" : "takes"}.`,
      Critic: `Listens to ${b.takes === 1 ? "the take" : `all ${b.takes}`} and picks the best.`,
      Mixer: "Balances the parts.",
      Mastering: "Finishes it for release.",
    },
  };
}
