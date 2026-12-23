import { describe, expect, it } from "vitest";
import { ApiError, type Schemas } from "@/lib/api/client";
import { activeOps, chatError, describeOp, needsResync, takeTime, effectRegions, gpuBlock, mockPeaks, sectionMarks } from "@/lib/studio";

const sections: Schemas["SectionOut"][] = [
  { name: "Intro", kind: "intro", duration_s: 10, energy: 0.2 },
  { name: "Chorus", kind: "chorus", duration_s: 30, energy: 1 },
];

function edits(batches: Schemas["EditsOut"]["batches"]): Schemas["EditsOut"] {
  return { version_id: "v1", version_number: 1, carries_over_to_new_versions: false, scope_note: "These edits belong to version 1. A new version starts with no edits; these stay on this one.", schema_version: 1, batches, effective: {}, can_undo: true, can_redo: false };
}

const reverb = { op: "add_effect", track: "mix", effect: "reverb", mix: 0.3, range: { start_s: 80, end_s: 90 } };
const gain = { op: "set_gain", track: "mix", db: -2, range: null };

describe("mockPeaks", () => {
  it("is deterministic per seed, in range, and louder where the plan has more energy", () => {
    const a = mockPeaks("v1", 40, sections, 400);
    expect(a).toEqual(mockPeaks("v1", 40, sections, 400));
    expect(a).not.toEqual(mockPeaks("v2", 40, sections, 400));
    expect(a).toHaveLength(400);
    expect(a.every((x) => x >= -1 && x <= 1)).toBe(true);
    const mean = (xs: number[]) => xs.reduce((s, x) => s + Math.abs(x), 0) / xs.length;
    expect(mean(a.slice(300))).toBeGreaterThan(mean(a.slice(0, 90)) * 1.5);
  });
});

describe("sectionMarks", () => {
  it("lays the plan's sections over the real length", () => {
    const marks = sectionMarks(sections, 20);
    expect(marks.map((m) => [m.name, m.start, m.end])).toEqual([
      ["Intro", 0, 5],
      ["Chorus", 5, 20],
    ]);
  });
  it("is empty without a plan or a length", () => {
    expect(sectionMarks([], 20)).toEqual([]);
    expect(sectionMarks(sections, 0)).toEqual([]);
  });
});

describe("edit list helpers", () => {
  it("leaves out undone batches", () => {
    const list = edits([
      { id: "b1", message_id: null, ops: [gain], undone: false },
      { id: "b2", message_id: null, ops: [reverb], undone: true },
    ]);
    expect(activeOps(list).map((x) => x.op)).toEqual([gain]);
    expect(effectRegions(list)).toEqual([]);
  });

  it("draws only ranged edits, as labelled regions on their lane", () => {
    const list = edits([{ id: "b1", message_id: null, ops: [gain, reverb], undone: false }]);
    expect(effectRegions(list)).toEqual([{ id: "b1-1", track: "mix", start: 80, end: 90, label: "Reverb 30 % wet" }]);
  });

  it("describes ops in plain words", () => {
    expect(describeOp(reverb)).toBe("Reverb 30 % wet on Mix, 1:20–1:30");
    expect(describeOp(gain)).toBe("Level -2 dB on Mix");
    expect(describeOp({ op: "set_pan", track: "mix", pan: -0.5 })).toBe("Pan 50 % left on Mix");
    expect(describeOp({ op: "filter", track: "drums", kind: "highpass", freq_hz: 120 })).toBe("High-pass 120 Hz on Drums");
  });
});

describe("gpuBlock", () => {
  it("blocks new audio only when a configured GPU is stopped or unknown", () => {
    expect(gpuBlock("stopped")).toMatch(/stopped/);
    expect(gpuBlock("unknown")).toMatch(/can’t tell/);
    expect(gpuBlock("running")).toBeNull();
    expect(gpuBlock("not_configured")).toBeNull();
    expect(gpuBlock(undefined)).toBeNull();
  });
});

describe("chatError", () => {
  it("shows the API's reason, hides server errors behind a plain sentence", () => {
    expect(chatError(new ApiError(409, { detail: "song has no finished version to edit yet" }))).toBe("song has no finished version to edit yet");
    expect(chatError(new ApiError(500, null))).toMatch(/Nothing was changed/);
    expect(chatError(new TypeError("fetch failed"))).toMatch(/connection/);
  });
});

describe("voice take sync (D-099)", () => {
  it("plays a late take ahead by its offset, never before zero", () => {
    expect(takeTime(10, 120)).toBeCloseTo(10.12);
    expect(takeTime(10, -80)).toBeCloseTo(9.92);
    expect(takeTime(0.05, -80)).toBe(0);
    expect(takeTime(3, null)).toBe(3);
  });
  it("re-aligns only past the drift tolerance", () => {
    expect(needsResync(10.05, 10)).toBe(false);
    expect(needsResync(10.2, 10)).toBe(true);
  });
});
