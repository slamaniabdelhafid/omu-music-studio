import { describe, expect, it } from "vitest";
import { INSPIRE_WARNING, missingField, modeNotes, type ModeDraft } from "./create-modes";

const base: ModeDraft = {
  prompt: "a late-night drive",
  lyrics: "",
  references: 0,
  autoMood: false,
  autoLength: false,
  inspire: false,
};

describe("missingField", () => {
  it("needs a description in the usual mode", () => {
    expect(missingField({ ...base, prompt: "  " })).toBe("prompt");
    expect(missingField(base)).toBeNull();
  });

  it("in inspire mode needs lyrics and a reference, not a description", () => {
    const inspire = { ...base, prompt: "", inspire: true };
    expect(missingField(inspire)).toBe("lyrics");
    expect(missingField({ ...inspire, lyrics: "la la" })).toBe("reference");
    expect(missingField({ ...inspire, lyrics: "la la", references: 1 })).toBeNull();
  });
});

describe("modeNotes", () => {
  it("says nothing when every switch is off", () => {
    expect(modeNotes(base)).toEqual([]);
  });

  it("says in simple words what each switch does", () => {
    expect(modeNotes({ ...base, autoMood: true })).toEqual([
      "Auto mood: the mood pad is not used, and the music model gets a short, free description.",
    ]);
    expect(modeNotes({ ...base, autoLength: true })).toEqual([
      "Auto length: the length comes from your lyrics and sections, not from the slider. At most 4 minutes.",
    ]);
    expect(modeNotes({ ...base, inspire: true })).toEqual([
      "Inspire: the style comes from your reference songs. The description is optional.",
    ]);
  });

  it("keeps the warning about commercial songs visible", () => {
    expect(INSPIRE_WARNING).toMatch(/commercial songs/);
    expect(INSPIRE_WARNING).toMatch(/private/);
  });
});
