import { expect, test, type Page } from "@playwright/test";
import { musicWav } from "./music";

/**
 * The static noise (D-128, D-132), checked on what the Studio really plays: the Engine renders all
 * tracks of a project in an OfflineAudioContext (the dev page /dev/audio-check), from a music
 * fixture in a 24-bit WAV, and the summed output is measured. The browser decodes the files
 * exactly as the Studio does.
 */

const FILES = "http://127.0.0.1:8999/fixture";
const SECONDS = 6;

async function serve(page: Page, files: Record<string, Buffer>) {
  await page.route(`${FILES}/**`, (route) => {
    const name = new URL(route.request().url()).pathname.split("/").pop() ?? "";
    const body = files[name];
    return body ? route.fulfill({ status: 200, body, contentType: "audio/wav", headers: { "access-control-allow-origin": "*" } }) : route.fulfill({ status: 404 });
  });
}

const clip = (id: string, asset: string) => ({ id, asset_id: asset, name: id, start: 0, offset: 0, duration: SECONDS, gain_db: 0, fade_in: 0, fade_out: 0, versions: [], active_version: null, intensity: 1, take: null });
const track = (id: string, kind: string, asset: string, extra: Record<string, unknown> = {}) => ({ id, name: id, kind, volume_db: 0, pan: 0, mute: false, solo: false, effects: [], clips: [clip(`c-${id}`, asset)], source_note: "", ...extra });
const doc = (tracks: unknown[]) => ({ schema_version: 1, title: "check", sample_rate: 48000, bpm: 96, time_signature: [4, 4], key: null, snap: true, grid: "1/4", latency_ms: 0, master: { volume_db: 0, limiter: true, ceiling_db: -1 }, loop: { enabled: false, start: 0, end: 0 }, tracks, meta: {} });

type Stats = { peak: number; nan: number; dc: number; rms: number; overs: number };
type Result = Stats & { frames: number; rate: number; decodedRates: Record<string, number>; raw: Stats; inputs: Record<string, Stats> };

async function render(page: Page, files: Record<string, string>, tracks: unknown[], rate = 48000): Promise<Result> {
  await page.goto("/dev/audio-check");
  await page.waitForFunction(() => typeof (window as unknown as { omuAudioCheck?: unknown }).omuAudioCheck === "function");
  return page.evaluate(
    async (input) => {
      const w = window as unknown as { omuAudioCheck: (i: unknown) => Promise<Result> };
      return w.omuAudioCheck(input);
    },
    { files, doc: doc(tracks), seconds: SECONDS, rate },
  );
}

/** What reaches the speakers: below full scale, no NaN, no DC, and it really played. Also before
 * the safety stage (`raw`): the mix, effects and limiter alone must not produce NaN or DC, and
 * the limiter must hold the sum to within about 1 dB of full scale (the safety stage only bends
 * what its fast attack lets through). */
function sane(r: Result, rawLimit = 1.12) {
  for (const x of [r, r.raw]) {
    expect(x.nan).toBe(0);
    expect(Math.abs(x.dc)).toBeLessThan(0.01);
    expect(x.rms).toBeGreaterThan(0.05);
  }
  expect(r.peak).toBeLessThan(1.0);
  expect(r.overs).toBe(0);
  expect(r.raw.peak).toBeLessThan(rawLimit);
}

/** The output is the input, level for level (within 3 %): nothing added, nothing lost. */
function unchanged(r: Result, input: Stats) {
  expect(r.raw.rms / input.rms).toBeGreaterThan(0.97);
  expect(r.raw.rms / input.rms).toBeLessThan(1.03);
  expect(r.rms / input.rms).toBeGreaterThan(0.97);
}

test("the original mix alone plays clean: no clipping, no NaN, no DC", async ({ page }) => {
  await serve(page, { "mix.wav": musicWav(SECONDS) });
  const r = await render(page, { mix: `${FILES}/mix.wav` }, [track("mix", "mix", "mix")]);
  sane(r);
  unchanged(r, r.inputs.mix);
  expect(r.raw.peak).toBeLessThan(1.0);
  expect(r.decodedRates.mix).toBe(48000);
});

test("five tracks together (four stems and the mix) stay below full scale", async ({ page }) => {
  // Real stems add up to about the mix; here four stems at 0.3–0.35 of the song plus the mix,
  // all unmuted: well over full scale before the master. The limiter and safety stage hold it.
  await serve(page, { "mix.wav": musicWav(SECONDS), "a.wav": musicWav(SECONDS, 48000, 0.35), "b.wav": musicWav(SECONDS, 48000, 0.3) });
  const r = await render(page, { mix: `${FILES}/mix.wav`, a: `${FILES}/a.wav`, b: `${FILES}/b.wav` }, [
    track("vocals", "ai_vocal", "a"),
    track("drums", "instrumental", "b"),
    track("bass", "instrumental", "a"),
    track("other", "instrumental", "b"),
    track("mix", "mix", "mix"),
  ]);
  sane(r);
});

test("the old mock view (four copies of the mix at half volume, twice the mix) can't clip either", async ({ page }) => {
  await serve(page, { "half.wav": musicWav(SECONDS, 48000, 0.5) });
  const tracks = ["vocals", "drums", "bass", "other"].map((id) => track(id, "instrumental", "half"));
  sane(await render(page, { half: `${FILES}/half.wav` }, tracks));
});

test("a file at another sample rate than the Studio's plays clean (resampled, not garbled)", async ({ page }) => {
  await serve(page, { "mix44.wav": musicWav(SECONDS, 44100) });
  const r = await render(page, { mix: `${FILES}/mix44.wav` }, [track("mix", "mix", "mix")], 48000);
  sane(r);
  unchanged(r, r.inputs.mix);
  expect(r.rate).toBe(48000);
});

test("loud effects (big compressor make-up, a resonant EQ) can't push the output over", async ({ page }) => {
  await serve(page, { "mix.wav": musicWav(SECONDS) });
  const fx = [
    { id: "e1", type: "eq", enabled: true, params: { low_gain_db: 12, high_gain_db: 12, mid_gain_db: 12, mid_freq_hz: 1000 } },
    { id: "e2", type: "compressor", enabled: true, params: { threshold_db: -30, ratio: 4, makeup_db: 24 } },
  ];
  // About 40 dB of boost into the limiter: its fast attack lets up to about 2 dB through, which the
  // safety stage then bends below full scale.
  sane(await render(page, { mix: `${FILES}/mix.wav` }, [track("mix", "mix", "mix", { volume_db: 6, effects: fx })]), 1.26);
});

test("an equalizer at its defaults leaves the sound as it was (it once fed back into itself: NaN)", async ({ page }) => {
  await serve(page, { "mix.wav": musicWav(SECONDS) });
  const plain = await render(page, { mix: `${FILES}/mix.wav` }, [track("mix", "mix", "mix")]);
  const eq = [{ id: "e1", type: "eq", enabled: true, params: {} }];
  const withEq = await render(page, { mix: `${FILES}/mix.wav` }, [track("mix", "mix", "mix", { effects: eq })]);
  sane(withEq);
  unchanged(withEq, plain.inputs.mix);
});
