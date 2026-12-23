import { describe, expect, it } from "vitest";
import { article, readBack, type BriefInput } from "@/lib/brief";

const base: BriefInput = {
  prompt: "a night drive", lyrics: "", valence: 0.8, energy: 0.8, texture: 0, tags: [],
  durationS: 150, referenceCount: 0, hasSample: false, takes: 3,
};

describe("readBack follows the Create switches (UX review 2026-12-10)", () => {
  it("names the set length and the pad mood by default", () => {
    const r = readBack(base);
    expect(r.headline).toContain("about 2:30 long");
    expect(r.crew["Session crew"]).toBe("Records 3 takes.");
  });

  it("Auto length doesn't claim a length", () => {
    const r = readBack({ ...base, autoLength: true });
    expect(r.headline).not.toContain("2:30");
    expect(r.headline).toContain("a length the plan picks (at most 4 min)");
    expect(r.crew.Arranger).not.toContain("2:30");
  });

  it("Auto mood doesn't name the pad's mood", () => {
    const r = readBack({ ...base, autoMood: true });
    expect(r.headline).toMatch(/^A song,/);
    expect(r.crew.Director).toBe("Reads your idea.");
  });

  it("shows the takes asked for", () => {
    expect(readBack({ ...base, takes: 2 }).crew["Session crew"]).toBe("Records 2 takes.");
  });
});

describe("the headline's article", () => {
  it("says \"A euphoric\", not \"An euphoric\"", () => {
    const r = readBack({ ...base, valence: 0.5, energy: 0.5 });
    expect(r.headline).toMatch(/^A euphoric song,/);
  });

  it("keeps \"An\" before a vowel sound", () => {
    expect(article("intense")).toBe("An");
    expect(article("acoustic")).toBe("An");
    expect(article("electronic")).toBe("An");
    expect(article("euphoric")).toBe("A");
    expect(article("melancholy")).toBe("A");
  });
});
