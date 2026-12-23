import { describe, expect, it } from "vitest";
import type { Schemas } from "@/lib/api/client";
import { gpuIdleNote, unpricedNote } from "@/lib/gpu";

const base: Schemas["GpuStatusOut"] = {
  status: "running",
  spend_usd: 3,
  cap_usd: 20,
  ask_at_usd: 15,
  unpriced_pods: 0,
  idle_stop_minutes: 30,
  terminates: true,
  setup_grace: false,
  song_holds: false,
  song_running: false,
  idle_stop_in_s: 600,
  session_cap_in_s: 2 * 3600,
};

describe("gpuIdleNote", () => {
  it("counts down to the terminate when nothing is queued", () => {
    expect(gpuIdleNote(base)).toBe("Terminates in 10 min unless a song is queued.");
  });

  it("says stop, not terminate, when the guard only stops", () => {
    expect(gpuIdleNote({ ...base, terminates: false, idle_stop_in_s: 61 })).toBe("Stops in 2 min unless a song is queued.");
  });

  it("names the setup time before the session's first song", () => {
    expect(gpuIdleNote({ ...base, setup_grace: true, idle_stop_in_s: 2400 })).toBe(
      "Terminates in 40 min unless a song is queued (setup time: the first song hasn’t run yet).",
    );
  });

  it("says when the idle clock starts while the first song runs", () => {
    expect(gpuIdleNote({ ...base, setup_grace: true, song_holds: true, song_running: true, idle_stop_in_s: null })).toBe(
      "The first song is running; after it finishes, the idle clock starts.",
    );
  });

  it("says queued, not running, for a song that waits", () => {
    expect(gpuIdleNote({ ...base, setup_grace: true, song_holds: true, idle_stop_in_s: null })).toBe(
      "The first song is queued; after it finishes, the idle clock starts.",
    );
  });

  it("keeps the GPU on while a later song is in the studio", () => {
    expect(gpuIdleNote({ ...base, song_holds: true, song_running: true, idle_stop_in_s: null })).toBe(
      "A song is running: the GPU stays on (unless spend reaches the cap or the session limit).",
    );
  });

  it("shows the session cap when it comes before the idle stop", () => {
    expect(gpuIdleNote({ ...base, idle_stop_in_s: 25 * 60, session_cap_in_s: 10 * 60 })).toBe(
      "Terminates in 10 min: the session cap.",
    );
  });

  it("warns of the session cap while a song holds the GPU", () => {
    expect(gpuIdleNote({ ...base, song_holds: true, song_running: true, idle_stop_in_s: null, session_cap_in_s: 600 })).toBe(
      "A song is running: the GPU stays on (unless spend reaches the cap or the session limit). The session cap comes in 10 min.",
    );
  });

  it("says nothing when the GPU isn't running or the session is unknown", () => {
    expect(gpuIdleNote({ ...base, status: "stopped" })).toBeNull();
    expect(gpuIdleNote({ ...base, song_holds: null })).toBeNull();
  });

  it("is due at the next check once the time is up", () => {
    expect(gpuIdleNote({ ...base, idle_stop_in_s: 0 })).toBe("Terminates at the next check unless a song is queued.");
  });
});

describe("unpricedNote", () => {
  it("says nothing when every charge is priced", () => {
    expect(unpricedNote(0)).toBeNull();
    expect(unpricedNote(undefined)).toBeNull();
  });
  it("names the stopped pods that aren't in the total and why a start is refused", () => {
    expect(unpricedNote(1)).toMatch(/^1 stopped pod isn’t priced yet/);
    expect(unpricedNote(2)).toMatch(/^2 stopped pods aren’t priced yet/);
    expect(unpricedNote(1)).toContain("gpu.py reconcile");
  });
});
