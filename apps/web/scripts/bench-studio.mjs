/**
 * Studio load and playback measurements (D-127), against the bench API (apps/api/scripts/bench).
 *
 *   node scripts/bench-studio.mjs SONG_ID [--web http://localhost:3200] [--api 127.0.0.1:8100]
 *                                 [--mbps 8] [--rtt 40] [--runs 2]
 *
 * Opens the Studio in Chromium with the network throttled like the SSH tunnel (--mbps down and
 * up, --rtt ms) and reports per open:
 * - shell_ms: the Studio's frame is on screen;
 * - first_waveform_ms: a clip shows a drawn waveform;
 * - audio_ready_ms: no clip is loading any more;
 * - first_sound_ms: Play is pressed ONCE, as soon as the Studio is on screen; the first moment the
 *   master meter shows signal (null: no sound within 30 s after the audio was ready);
 * - total_mb and the audio requests; main_thread_cpu_pct over 10 s of playback; js_heap_mb.
 * Runs share one browser profile on disk (as a person's browser), so run 2 shows what a reopen
 * costs with the browser's caches. Refuses a web app not wired to --api.
 */
import { chromium } from "@playwright/test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const args = process.argv.slice(2);
const song = args[0];
const opt = (name, def) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : def;
};
const WEB = opt("web", "http://localhost:3200");
const API = opt("api", "127.0.0.1:8100");
const MBPS = Number(opt("mbps", "8"));
const RTT = Number(opt("rtt", "40"));
const RUNS = Number(opt("runs", "2"));
if (!song) {
  console.error(
    "usage: node scripts/bench-studio.mjs SONG_ID [--web URL] [--api HOST:PORT] [--mbps N] [--rtt MS] [--runs N]",
  );
  process.exit(2);
}

const profile = mkdtempSync(join(tmpdir(), "omu-bench-"));
const context = await chromium.launchPersistentContext(profile, {
  viewport: { width: 1600, height: 960 },
  args: ["--autoplay-policy=no-user-gesture-required"],
});
const results = [];
try {
  for (let run = 1; run <= RUNS; run++) {
    const page = await context.newPage();
    const cdp = await context.newCDPSession(page);
    await cdp.send("Network.enable");
    if (MBPS > 0)
      await cdp.send("Network.emulateNetworkConditions", {
        offline: false,
        latency: RTT,
        downloadThroughput: (MBPS * 1e6) / 8,
        uploadThroughput: (MBPS * 1e6) / 8,
      });
    await cdp.send("Performance.enable");
    let bytes = 0;
    let wired = false;
    const audio = [];
    const reqs = new Map();
    cdp.on("Network.responseReceived", (e) => {
      if (e.response.url.includes(API)) wired = true;
      reqs.set(e.requestId, {
        url: e.response.url,
        status: e.response.status,
        type: e.response.mimeType,
        cache: e.response.fromDiskCache || e.response.fromServiceWorker,
      });
    });
    cdp.on("Network.loadingFinished", (e) => {
      bytes += e.encodedDataLength;
      const r = reqs.get(e.requestId);
      if (r && /\/files\//.test(r.url))
        audio.push({
          file: r.url.split("?")[0].split("/").slice(-1)[0],
          status: r.status,
          type: r.type,
          mb: +(e.encodedDataLength / 1e6).toFixed(2),
          cached: !!r.cache,
        });
    });
    const t0 = Date.now();
    await page.goto(`${WEB}/songs/${song}/studio`, { waitUntil: "commit" });
    await page.getByTestId("studio").waitFor({ timeout: 120_000 });
    const shell = Date.now() - t0;
    if (!wired) {
      console.error(
        `Refused: ${WEB} does not talk to the bench API at ${API}.`,
      );
      process.exit(3);
    }
    // Once, as soon as the Studio can act on it (its clips are drawn by the client: hydrated).
    await page.getByTestId("clip").first().waitFor({ timeout: 120_000 });
    await page.getByTestId("play").click();
    let firstWave = null;
    let ready = null;
    let firstSound = null;
    const deadline = Date.now() + 15 * 60_000;
    while (Date.now() < deadline && (ready === null || firstSound === null)) {
      const st = await page.evaluate(() => {
        const drawn = [
          ...document.querySelectorAll('[data-testid="clip"] canvas'),
        ].some((c) => {
          const ctx = c.getContext("2d");
          if (!ctx || !c.width || !c.height) return false;
          const d = ctx.getImageData(0, 0, c.width, c.height).data;
          let n = 0;
          for (let i = 3; i < d.length; i += 4 * 7) if (d[i] > 0) n++;
          return n > 200;
        });
        const clips = [...document.querySelectorAll('[data-testid="clip"]')];
        const loading =
          clips.length === 0 ||
          clips.some((c) => c.hasAttribute("data-loading")) ||
          [...document.querySelectorAll('[role="status"]')].some((e) =>
            /Loading audio/.test(e.textContent ?? ""),
          );
        const m = document.querySelector('[data-testid="master-meter"]');
        const level = m
          ? parseFloat(m.style.width || m.style.height || "0")
          : -1;
        return { drawn, loading, level };
      });
      const now = Date.now() - t0;
      if (st.drawn && firstWave === null) firstWave = now;
      if (!st.loading && ready === null) ready = now;
      if (st.level > 0 && firstSound === null) firstSound = now;
      if (ready !== null && firstSound === null && now - ready > 30_000) break; // silent for good
      await page.waitForTimeout(100);
    }
    const metric = async () =>
      Object.fromEntries(
        (await cdp.send("Performance.getMetrics")).metrics.map((m) => [
          m.name,
          m.value,
        ]),
      );
    const a = await metric();
    await page.waitForTimeout(10_000);
    const b = await metric();
    results.push({
      run,
      shell_ms: shell,
      first_waveform_ms: firstWave,
      audio_ready_ms: ready,
      first_sound_ms: firstSound,
      total_mb: +(bytes / 1e6).toFixed(1),
      audio,
      main_thread_cpu_pct: +(
        ((b.TaskDuration - a.TaskDuration) / 10) *
        100
      ).toFixed(1),
      js_heap_mb: +(b.JSHeapUsedSize / 1e6).toFixed(0),
    });
    await page.close();
  }
} finally {
  await context.close();
  rmSync(profile, { recursive: true, force: true });
}
console.log(
  JSON.stringify({ web: WEB, song, mbps: MBPS, rtt_ms: RTT, results }, null, 2),
);
