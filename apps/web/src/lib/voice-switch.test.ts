import { describe, expect, it } from "vitest";
import { voiceSwitch } from "./voice-switch";

const DISCLOSURE = "Vocals: AI-converted to the owner's own voice. Music: AI-generated.";
const ready = { id: "p1", name: "My voice", status: "ready", converter: "applio" };

describe("voiceSwitch", () => {
  it("is off and says so while the list loads", () => {
    expect(voiceSwitch(undefined)).toMatchObject({ enabled: false, profiles: [] });
  });

  it("says what to do when the list can't be loaded (no endless 'Checking')", () => {
    const s = voiceSwitch(undefined, true);
    expect(s.enabled).toBe(false);
    expect(s.reason).toMatch(/Reload the page/);
  });

  it("is off when the server can't convert, even with a profile", () => {
    const s = voiceSwitch({ conversion: false, disclosure: DISCLOSURE, profiles: [ready] });
    expect(s.enabled).toBe(false);
    expect(s.reason).toMatch(/off: it works only during a GPU session/);
    expect(s.reason).toMatch(/session start/);
  });

  it("is off without a ready profile", () => {
    const s = voiceSwitch({ conversion: true, disclosure: DISCLOSURE, profiles: [{ ...ready, status: "training" }] });
    expect(s.enabled).toBe(false);
    expect(s.reason).toMatch(/no voice model/i);
    expect(s.reason).toMatch(/scripts\/voice\.py/);
  });

  it("is on with a ready profile and carries the disclosure", () => {
    const s = voiceSwitch({ conversion: true, disclosure: DISCLOSURE, profiles: [ready] });
    expect(s).toEqual({ enabled: true, reason: null, profiles: [ready], disclosure: DISCLOSURE });
  });
});
