/**
 * The Studio's effects (D-118): names, ranges and defaults mirror the server
 * (apps/api/src/omu/studio/model.py EFFECT_PARAMS), and each has a Web Audio version for the
 * live preview. The export is rendered on the server with pedalboard. These match closely: EQ
 * gains, compressor (Web Audio's automatic make-up gain is cancelled), delay, chorus. These are approximations in the preview: reverb (a generated impulse
 * here, Freeverb on the server), de-esser (a static high-shelf cut here, a dynamic de-esser on the
 * server), limiter (Web Audio's compressor) and the noise gate (not in the preview at all).
 */
import type { Effect, EffectType } from "./model";
import { uid } from "./model";

export type ParamSpec = { key: string; label: string; min: number; max: number; def: number; step: number; unit: string };

const p = (key: string, label: string, min: number, max: number, def: number, step: number, unit = ""): ParamSpec => ({ key, label, min, max, def, step, unit });

export const EFFECTS: Record<EffectType, { label: string; params: ParamSpec[]; previewNote?: string }> = {
  eq: {
    label: "Equalizer",
    params: [
      p("low_cut_hz", "Low cut", 20, 400, 20, 1, "Hz"),
      p("low_gain_db", "Low", -12, 12, 0, 0.5, "dB"),
      p("mid_gain_db", "Mid", -12, 12, 0, 0.5, "dB"),
      p("mid_freq_hz", "Mid freq", 200, 6000, 1000, 10, "Hz"),
      p("high_gain_db", "High", -12, 12, 0, 0.5, "dB"),
    ],
  },
  compressor: {
    label: "Compressor",
    params: [
      p("threshold_db", "Threshold", -60, 0, -18, 0.5, "dB"),
      p("ratio", "Ratio", 1, 20, 3, 0.1, ":1"),
      p("attack_ms", "Attack", 0.1, 200, 10, 0.1, "ms"),
      p("release_ms", "Release", 10, 1000, 120, 1, "ms"),
      p("makeup_db", "Make-up", 0, 24, 0, 0.5, "dB"),
    ],
  },
  reverb: {
    label: "Reverb",
    params: [
      p("amount", "Amount", 0, 1, 0.25, 0.01),
      p("room_size", "Room size", 0, 1, 0.5, 0.01),
      p("decay", "Decay", 0, 1, 0.5, 0.01),
      p("dry_wet", "Wet/dry", 0, 1, 0.3, 0.01),
    ],
    previewNote: "The preview's reverb is close to, not identical with, the export's.",
  },
  delay: {
    label: "Delay",
    params: [p("time_ms", "Time", 20, 2000, 375, 1, "ms"), p("feedback", "Feedback", 0, 0.9, 0.3, 0.01), p("dry_wet", "Wet/dry", 0, 1, 0.25, 0.01)],
  },
  chorus: {
    label: "Chorus",
    params: [p("rate_hz", "Rate", 0.05, 5, 1, 0.05, "Hz"), p("depth", "Depth", 0, 1, 0.3, 0.01), p("dry_wet", "Wet/dry", 0, 1, 0.4, 0.01)],
  },
  gate: {
    label: "Noise gate",
    params: [p("threshold_db", "Threshold", -90, 0, -50, 1, "dB"), p("release_ms", "Release", 5, 500, 100, 1, "ms")],
    previewNote: "Heard in the export only: the browser preview has no noise gate.",
  },
  deesser: {
    label: "De-esser",
    params: [p("frequency_hz", "Frequency", 3000, 10000, 6500, 50, "Hz"), p("amount_db", "Amount", 0, 18, 6, 0.5, "dB")],
    previewNote: "The preview approximates it with a fixed cut; the export's de-esser reacts to the voice.",
  },
  limiter: {
    label: "Limiter",
    params: [p("ceiling_db", "Ceiling", -12, 0, -1, 0.1, "dB"), p("release_ms", "Release", 1, 500, 80, 1, "ms")],
  },
};

export const EFFECT_ORDER: EffectType[] = ["eq", "compressor", "deesser", "gate", "chorus", "delay", "reverb", "limiter"];

export function makeEffect(type: EffectType): Effect {
  return { id: uid(), type, enabled: true, params: Object.fromEntries(EFFECTS[type].params.map((s) => [s.key, s.def])) };
}

export function param(fx: Effect, key: string): number {
  const spec = EFFECTS[fx.type].params.find((s) => s.key === key);
  const v = fx.params[key] ?? spec?.def ?? 0;
  return spec ? Math.min(Math.max(v, spec.min), spec.max) : v;
}

// --- Web Audio --------------------------------------------------------------------------------

export type FxNode = { input: AudioNode; output: AudioNode; dispose: () => void };

const db = (x: number) => Math.pow(10, x / 20);

/**
 * Web Audio's DynamicsCompressorNode adds automatic make-up gain: (1 / fullRangeGain)^0.6, where
 * fullRangeGain is what the curve does to a 0 dBFS input (the spec's algorithm). pedalboard's
 * compressor, used by the export, adds none, so the preview cancels it: this is the gain (dB) to
 * apply after the node. Above the knee the curve gives threshold + (0 - threshold) / ratio.
 */
export function makeupCancelDb(thresholdDb: number, ratio: number): number {
  const fullRange = thresholdDb * (1 - 1 / Math.max(ratio, 1)); // dB, <= 0
  return 0.6 * fullRange; // the negative of the automatic make-up
}

const impulses = new Map<string, AudioBuffer>();

/** A decaying-noise impulse response: a simple, honest room. Cached per shape. */
function impulse(ctx: BaseAudioContext, room: number, decay: number): AudioBuffer {
  const seconds = 0.3 + room * 3.2;
  const key = `${ctx.sampleRate}:${seconds.toFixed(2)}:${decay.toFixed(2)}`;
  const hit = impulses.get(key);
  if (hit) return hit;
  const n = Math.floor(seconds * ctx.sampleRate);
  const buf = ctx.createBuffer(2, n, ctx.sampleRate);
  const power = 1.5 + (1 - decay) * 4;
  let seed = 7;
  const rand = () => ((seed = (seed * 16807) % 2147483647) / 2147483647) * 2 - 1;
  for (let ch = 0; ch < 2; ch++) {
    const d = buf.getChannelData(ch);
    for (let i = 0; i < n; i++) d[i] = rand() * Math.pow(1 - i / n, power);
  }
  impulses.set(key, buf);
  return buf;
}

function wetDry(ctx: BaseAudioContext, wet: number, dry: number, build: (input: AudioNode) => AudioNode, extra: AudioNode[] = []): FxNode {
  const input = ctx.createGain();
  const output = ctx.createGain();
  const dryG = ctx.createGain();
  const wetG = ctx.createGain();
  dryG.gain.value = dry;
  wetG.gain.value = wet;
  input.connect(dryG).connect(output);
  build(input).connect(wetG).connect(output);
  return { input, output, dispose: () => [input, output, dryG, wetG, ...extra].forEach((n) => n.disconnect()) };
}

export function buildEffect(ctx: BaseAudioContext, fx: Effect): FxNode | null {
  if (!fx.enabled) return null;
  const v = (k: string) => param(fx, k);
  switch (fx.type) {
    case "eq": {
      const nodes: BiquadFilterNode[] = [];
      if (v("low_cut_hz") > 20) {
        const hp = ctx.createBiquadFilter();
        hp.type = "highpass";
        hp.frequency.value = v("low_cut_hz");
        nodes.push(hp);
      }
      const low = ctx.createBiquadFilter();
      low.type = "lowshelf";
      low.frequency.value = 120;
      low.gain.value = v("low_gain_db");
      const mid = ctx.createBiquadFilter();
      mid.type = "peaking";
      mid.frequency.value = v("mid_freq_hz");
      mid.Q.value = 1;
      mid.gain.value = v("mid_gain_db");
      const high = ctx.createBiquadFilter();
      high.type = "highshelf";
      high.frequency.value = 8000;
      high.gain.value = v("high_gain_db");
      nodes.push(low, mid, high);
      // In series. (Starting the chain from nodes[0] itself wired it into itself: a feedback loop
      // with no delay, which made the track's output NaN. D-132.)
      nodes.slice(1).reduce<AudioNode>((a, b) => a.connect(b), nodes[0]);
      return { input: nodes[0], output: nodes[nodes.length - 1], dispose: () => nodes.forEach((n) => n.disconnect()) };
    }
    case "compressor": {
      const c = ctx.createDynamicsCompressor();
      c.threshold.value = v("threshold_db");
      c.ratio.value = Math.min(v("ratio"), 20);
      c.attack.value = v("attack_ms") / 1000;
      c.release.value = v("release_ms") / 1000;
      c.knee.value = 0;
      const g = ctx.createGain();
      g.gain.value = db(v("makeup_db") + makeupCancelDb(v("threshold_db"), Math.min(v("ratio"), 20)));
      c.connect(g);
      return { input: c, output: g, dispose: () => [c, g].forEach((n) => n.disconnect()) };
    }
    case "reverb": {
      const conv = ctx.createConvolver();
      conv.buffer = impulse(ctx, v("room_size"), v("decay"));
      return wetDry(ctx, Math.min(1, v("dry_wet") * v("amount") * 2), 1 - v("dry_wet"), (i) => i.connect(conv), [conv]);
    }
    case "delay": {
      const d = ctx.createDelay(2.5);
      d.delayTime.value = v("time_ms") / 1000;
      const fb = ctx.createGain();
      fb.gain.value = v("feedback");
      d.connect(fb).connect(d);
      const mix = v("dry_wet");
      return wetDry(ctx, mix, 1 - mix, (i) => i.connect(d), [d, fb]);
    }
    case "chorus": {
      const d = ctx.createDelay(0.1);
      d.delayTime.value = 0.007;
      const lfo = ctx.createOscillator();
      lfo.frequency.value = v("rate_hz");
      const depth = ctx.createGain();
      depth.gain.value = 0.004 * v("depth");
      lfo.connect(depth).connect(d.delayTime);
      lfo.start();
      const mix = v("dry_wet");
      const node = wetDry(ctx, mix, 1 - mix, (i) => i.connect(d), [d, depth]);
      return { ...node, dispose: () => (lfo.stop(), lfo.disconnect(), node.dispose()) };
    }
    case "deesser": {
      const shelf = ctx.createBiquadFilter();
      shelf.type = "highshelf";
      shelf.frequency.value = v("frequency_hz");
      shelf.gain.value = -v("amount_db") / 2;
      return { input: shelf, output: shelf, dispose: () => shelf.disconnect() };
    }
    case "limiter": {
      const c = ctx.createDynamicsCompressor();
      c.threshold.value = v("ceiling_db");
      c.ratio.value = 20;
      c.knee.value = 0;
      c.attack.value = 0.001;
      c.release.value = v("release_ms") / 1000;
      const g = ctx.createGain();
      g.gain.value = db(makeupCancelDb(v("ceiling_db"), 20));
      c.connect(g);
      return { input: c, output: g, dispose: () => [c, g].forEach((n) => n.disconnect()) };
    }
    case "gate":
      return null; // export only (see the note above)
  }
}
