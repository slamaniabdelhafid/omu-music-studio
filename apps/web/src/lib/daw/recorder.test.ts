import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Mic } from "./recorder";

/** Mic without a browser: a fake AudioContext and a fake worklet port. The worklet's answers are
 * delivered by hand, so the tests decide when they arrive (D-179). */
function fakeMic() {
  const node = () => ({ connect: (n: unknown) => n, disconnect: () => {}, gain: { value: 0, setTargetAtTime: () => {} }, fftSize: 0 });
  const ctx = { createGain: node, createAnalyser: node, destination: {}, currentTime: 0 } as unknown as AudioContext;
  const mic = new Mic(ctx);
  const sent: { cmd: string; session?: number }[] = [];
  const internals = mic as unknown as { node: unknown; onWorklet: (e: { data: unknown }) => void };
  internals.node = { port: { postMessage: (m: { cmd: string; session?: number }) => sent.push(m) }, disconnect: () => {} };
  const session = () => [...sent].reverse().find((m) => m.cmd === "start")?.session;
  const data = (n: number, s = session()) => internals.onWorklet({ data: { type: "data", samples: new Float32Array(n), session: s } });
  const done = (s = session()) => internals.onWorklet({ data: { type: "done", session: s } });
  return { mic, data, done, session };
}

describe("Mic: a take gets all of its own samples and none of another's (D-179)", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("a take stopped soon after the last one isn't cut short by the last one's safety timer", async () => {
    const { mic, data, done } = fakeMic();
    mic.start(0);
    data(100);
    const first = mic.stop();
    done();
    expect((await first).length).toBe(100);
    vi.advanceTimersByTime(1200); // a quick second take, stopped 1.2 s after the first
    mic.start(1);
    data(300);
    const second = mic.stop();
    vi.advanceTimersByTime(400); // the first stop's 1.5 s fallback would fire now
    data(200); // the rest of the second take arrives, then its end
    done();
    expect((await second).length).toBe(500);
  });

  it("a late answer of the last take never lands in the next one", async () => {
    const { mic, data, done, session } = fakeMic();
    mic.start(0);
    const old = session();
    const first = mic.stop();
    vi.advanceTimersByTime(1600); // the worklet is slow: the fallback hands over what arrived
    expect((await first).length).toBe(0);
    mic.start(1);
    data(300); // the new take's first samples
    data(999, old); // then the old take's late block and end
    done(old);
    data(200);
    const second = mic.stop();
    done();
    expect((await second).length).toBe(500);
  });

  it("stopping twice (Space and the toolbar at once) gives the same take to both", async () => {
    const { mic, data, done } = fakeMic();
    mic.start(0);
    data(100);
    const got: number[] = [];
    void mic.stop().then((x) => got.push(x.length));
    void mic.stop().then((x) => got.push(x.length));
    done();
    await vi.runAllTimersAsync();
    expect(got).toEqual([100, 100]); // before: the first stop never finished
  });
});
