"use client";

/**
 * Development-only (404 in production, see ../layout.tsx): renders the Studio's real playback
 * chain (the Engine, its tracks, effects, limiter and safety stage) in an OfflineAudioContext and
 * measures the output (D-132). Browser tests call `window.omuAudioCheck(...)`; nothing is shown.
 */
import { useEffect } from "react";
import { Engine } from "@/lib/daw/engine";
import { normalize, type ProjectDoc } from "@/lib/daw/model";

export type AudioCheckInput = { files: Record<string, string>; doc: unknown; seconds: number; rate: number };
export type Stats = { peak: number; nan: number; dc: number; rms: number; overs: number };
export type AudioCheckResult = Stats & { frames: number; rate: number; decodedRates: Record<string, number>; raw: Stats; inputs: Record<string, Stats> };

function stats(buf: AudioBuffer): Stats {
  let peak = 0;
  let nan = 0;
  let sum = 0;
  let sq = 0;
  let overs = 0;
  let n = 0;
  for (let ch = 0; ch < buf.numberOfChannels; ch++) {
    const d = buf.getChannelData(ch);
    for (let i = 0; i < d.length; i++) {
      const v = d[i];
      if (!Number.isFinite(v)) {
        nan++;
        continue;
      }
      const a = Math.abs(v);
      if (a > peak) peak = a;
      if (a >= 1) overs++;
      sum += v;
      sq += v * v;
      n++;
    }
  }
  return { peak, nan, dc: n ? sum / n : 0, rms: n ? Math.sqrt(sq / n) : 0, overs };
}

/** Render the project once through the whole chain and once without the safety stage (`raw`:
 * what the mix, effects and limiter deliver), and measure each input file too. */
async function check({ files, doc, seconds, rate }: AudioCheckInput): Promise<AudioCheckResult> {
  const data: Record<string, ArrayBuffer> = {};
  for (const [id, url] of Object.entries(files)) data[id] = await (await fetch(url)).arrayBuffer();
  const inputs: Record<string, Stats> = {};
  const decodedRates: Record<string, number> = {};
  const render = async (safety: boolean) => {
    const ctx = new OfflineAudioContext(2, Math.round(seconds * rate), rate);
    const engine = new Engine(ctx, { safety });
    for (const [id, bytes] of Object.entries(data)) {
      const buf = await ctx.decodeAudioData(bytes.slice(0));
      decodedRates[id] = buf.sampleRate;
      inputs[id] = stats(buf);
      engine.put(id, buf);
    }
    engine.setDoc(normalize(doc) as ProjectDoc);
    engine.play(0);
    return ctx.startRendering();
  };
  const out = await render(true);
  const raw = stats(await render(false));
  return { ...stats(out), frames: out.length, rate: out.sampleRate, decodedRates, raw, inputs };
}

declare global {
  interface Window {
    omuAudioCheck?: typeof check;
  }
}

export default function AudioCheckPage() {
  useEffect(() => {
    window.omuAudioCheck = check;
    return () => {
      delete window.omuAudioCheck;
    };
  }, []);
  return <p>Audio check: tests call window.omuAudioCheck.</p>;
}
