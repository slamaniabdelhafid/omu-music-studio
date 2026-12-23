import { expect, test, type Page } from "@playwright/test";
import { FakeApi, SONG_ID } from "./fake-api";

/**
 * Performance budgets (Phase 4, D-136), on the development server (slower than a production
 * build, so these limits are generous for a real browser): 8 tracks play while the timeline is
 * scrolled and zoomed without long main-thread stalls, and a long looped playback doesn't keep
 * growing memory.
 */

async function open(page: Page, api: FakeApi) {
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByTestId("audio-loading")).toHaveCount(0, { timeout: 60_000 });
}

test("8 tracks: playing, scrolling and zooming stay smooth", async ({ page }) => {
  const api = new FakeApi({ extraTracks: 5 }); // 3 with audio + My Vocals + 5 = 9 tracks, 8 playing
  await open(page, api);
  await expect(page.getByTestId("track-header")).toHaveCount(9);
  await page.evaluate(() => {
    const w = window as unknown as { __long: number[]; __frames: number };
    w.__long = [];
    w.__frames = 0;
    new PerformanceObserver((l) => l.getEntries().forEach((e) => w.__long.push(e.duration))).observe({ type: "longtask", buffered: false });
    const tick = () => {
      w.__frames++;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  await page.getByTestId("play").click();
  const lane = (await page.getByTestId("lane").first().boundingBox())!;
  await page.mouse.move(lane.x + 300, lane.y + 40);
  const t0 = Date.now();
  for (let i = 0; i < 6; i++) {
    await page.getByRole("button", { name: i % 2 ? "Zoom out" : "Zoom in" }).click();
    await page.keyboard.down("Shift");
    await page.mouse.wheel(0, 120);
    await page.keyboard.up("Shift");
    await page.waitForTimeout(500);
  }
  const secs = (Date.now() - t0) / 1000;
  const { long, frames } = await page.evaluate(() => {
    const w = window as unknown as { __long: number[]; __frames: number };
    return { long: w.__long, frames: w.__frames };
  });
  // Smooth: well over 30 frames a second on average, and no stall a person would feel.
  expect(frames / secs).toBeGreaterThan(30);
  expect(Math.max(0, ...long)).toBeLessThan(250);
  expect(long.filter((d) => d > 100).length).toBeLessThanOrEqual(2);
});

test("a long looped playback doesn't keep growing memory", async ({ page }) => {
  const api = new FakeApi({ extraTracks: 5 });
  await open(page, api);
  // A one-bar loop: it wraps every 2 s at 120 BPM, scheduling every clip again each time.
  const ruler = (await page.getByTestId("ruler").boundingBox())!;
  await page.mouse.move(ruler.x + 5, ruler.y + 10);
  await page.mouse.down();
  await page.mouse.move(ruler.x + 5 + ruler.width / 12, ruler.y + 10, { steps: 5 });
  await page.mouse.up();
  await page.getByTestId("play").click();
  // Precise numbers need Chromium's --enable-precise-memory-info (playwright.config.ts). The heap
  // is read after a garbage collection (D-180): without it the reading swings by several MB with
  // the collector's timing (measured: -2.1 to -6.3 MB over the same 30 s; one CI run +2.4 MB), with
  // it by under 0.3 MB, so 2 MB of growth is a real leak.
  const cdp = await page.context().newCDPSession(page);
  const heap = async () => {
    await cdp.send("HeapProfiler.collectGarbage");
    return page.evaluate(() => (performance as unknown as { memory?: { usedJSHeapSize: number } }).memory?.usedJSHeapSize ?? -1);
  };
  const position = async () => {
    const [m, s] = ((await page.getByTestId("position").textContent()) ?? "0:0").split(":");
    return Number(m) * 60 + Number(s);
  };
  await page.waitForTimeout(6000);
  const a = await heap();
  expect(a).toBeGreaterThan(0);
  // It really loops: the position keeps coming back under the loop's end.
  let max = 0;
  for (let i = 0; i < 30; i++) {
    await page.waitForTimeout(1000); // 30 s: about 15 loop passes
    max = Math.max(max, await position());
  }
  expect(max).toBeLessThan(3);
  const b = await heap();
  // Under 2 MB over 15 passes (a leak of the old kind, a set of nodes and closures per pass for
  // every clip, grows steadily); the long-run figure is in docs/improve/STATUS.md.
  expect(b - a).toBeLessThan(2e6);
  await page.getByTestId("play").click();
});

// The long run (OMU_LONG_MINUTES=10 npx playwright test e2e/perf.spec.ts -g "long run"): the
// heap sampled every minute of a one-bar loop; reported, and it must not trend upwards.
test("long run: memory over minutes of looping", async ({ page }) => {
  const minutes = Number(process.env.OMU_LONG_MINUTES ?? 0);
  test.skip(!minutes, "set OMU_LONG_MINUTES to run it");
  test.setTimeout((minutes + 3) * 60_000);
  await open(page, new FakeApi({ extraTracks: 5 }));
  const ruler = (await page.getByTestId("ruler").boundingBox())!;
  await page.mouse.move(ruler.x + 5, ruler.y + 10);
  await page.mouse.down();
  await page.mouse.move(ruler.x + 5 + ruler.width / 12, ruler.y + 10, { steps: 5 });
  await page.mouse.up();
  await page.getByTestId("play").click();
  const heap = () => page.evaluate(() => (performance as unknown as { memory: { usedJSHeapSize: number } }).memory.usedJSHeapSize);
  const samples: number[] = [];
  for (let m = 0; m <= minutes; m++) {
    samples.push(await heap());
    if (m < minutes) await page.waitForTimeout(60_000);
  }
  console.log(`LONGRUN heap MB per minute: ${samples.map((x) => (x / 1e6).toFixed(1)).join(", ")}`);
  // The second half grows by less than 3 MB in all (a leak grows with every pass).
  const half = samples.slice(Math.floor(samples.length / 2));
  expect(Math.max(...half) - half[0]).toBeLessThan(3e6);
});
