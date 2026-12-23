import { describe, expect, it } from "vitest";
import { durationInText, lengthNotes, LONG_SONG_S } from "./length-notes";

describe("durationInText", () => {
  it.each([
    ["about 100 seconds", 100],
    ["make it 90 sec, dreamy", 90],
    ["roughly 45s", 45],
    ["a 2 minute song", 120],
    ["2.5 minutes of phonk", 150],
    ["keep it to 1:40", 100],
    ["3 min", 180],
  ])("reads %j as %i s", (text, seconds) => {
    expect(durationInText(text)).toBe(seconds);
  });

  it.each(["130 BPM phonk", "808 bass", "a 2000s anthem", "4/4 groove", "no length here", "at 3:30am"])(
    "finds no length in %j",
    (text) => {
      // "3:30am" is a clock time, not a length.
      expect(durationInText(text)).toBeNull();
    },
  );
});

describe("lengthNotes", () => {
  it("says nothing for an ordinary length and no length in the description", () => {
    expect(lengthNotes("Brazilian phonk, 130 BPM", 150)).toEqual([]);
  });

  it("warns above 240 seconds", () => {
    expect(LONG_SONG_S).toBe(240);
    expect(lengthNotes("", 240)).toEqual([]);
    expect(lengthNotes("", 250)).toEqual([
      "Songs over 4 minutes can repeat themselves. A shorter length usually holds together better.",
    ]);
  });

  it("says the slider wins when the description asks for another length", () => {
    expect(lengthNotes("about 100 seconds, French", 150)).toEqual([
      "Your description mentions about 1:40, but the Length slider (about 2:30) sets the length.",
    ]);
  });

  it("stays quiet when the description agrees with the slider", () => {
    expect(lengthNotes("about 2:30 long", 150)).toEqual([]);
    expect(lengthNotes("around 145 seconds", 150)).toEqual([]);
  });
});
