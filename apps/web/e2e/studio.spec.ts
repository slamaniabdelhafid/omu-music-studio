import { expect, test, type Page } from "@playwright/test";
import { FakeApi, SONG_ID } from "./fake-api";

const SHOTS = "e2e/screenshots";

async function open(page: Page, api: FakeApi) {
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByText("Loading audio")).toHaveCount(0, { timeout: 30_000 });
}

async function position(page: Page): Promise<number> {
  const t = (await page.getByTestId("position").textContent()) ?? "00:00.000";
  const [m, s] = t.split(":");
  return Number(m) * 60 + Number(s);
}

/** Pixels in the clip's canvas that aren't empty: the waveform was really drawn. */
async function drawnPixels(page: Page, index: number): Promise<number> {
  return page.getByTestId("clip").nth(index).locator("canvas").evaluate((c: HTMLCanvasElement) => {
    const d = c.getContext("2d")!.getImageData(0, 0, c.width, c.height).data;
    let n = 0;
    for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n++;
    return n;
  });
}

test("opens a song with its stems as tracks, real waveforms, and plays in sync", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  await expect(page.getByTestId("track-header")).toHaveCount(4);
  for (const name of ["AI Vocals", "Drums", "Original mix", "My Vocals"]) await expect(page.getByTestId("track-header").filter({ hasText: name })).toBeVisible();
  await expect(page.getByTestId("clip")).toHaveCount(3);
  expect(await drawnPixels(page, 0)).toBeGreaterThan(500);
  await page.screenshot({ path: `${SHOTS}/01-open.png` });

  await page.getByTestId("play").click();
  await page.waitForTimeout(1500);
  const p1 = await position(page);
  expect(p1).toBeGreaterThan(0.8);
  await page.getByTestId("play").click(); // pause
  const paused = await position(page);
  await page.waitForTimeout(600);
  expect(await position(page)).toBeCloseTo(paused, 1);

  // Click the ruler: playback starts from there.
  const ruler = page.getByTestId("ruler");
  const box = (await ruler.boundingBox())!;
  await ruler.click({ position: { x: box.width / 2, y: 10 } });
  await page.waitForTimeout(500);
  expect(await position(page)).toBeGreaterThan(9);
  await page.getByTestId("stop").click();
  await expect(page.getByTestId("position")).toHaveText("00:00.000");
});

test("mute and solo", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  const mute = page.getByRole("button", { name: "Mute Drums", exact: true });
  await mute.click();
  await expect(mute).toHaveAttribute("aria-pressed", "true");
  const solo = page.getByRole("button", { name: "Solo AI Vocals", exact: true });
  await solo.click();
  await expect(solo).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("save-state")).toHaveText("Saved", { timeout: 10_000 });
  const saved = api.saves.at(-1) as { tracks: { name: string; mute: boolean; solo: boolean }[] };
  expect(saved.tracks.find((t) => t.name === "Drums")!.mute).toBe(true);
  expect(saved.tracks.find((t) => t.name === "AI Vocals")!.solo).toBe(true);
});

test("split, move, trim, undo/redo, and the project is the same after a reload", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  const clips = page.getByTestId("clip");
  // Put the playhead at 6 s (click an empty part of the lane area moves it) and split the vocal.
  const ruler = page.getByTestId("ruler");
  const vocal = clips.first();
  await vocal.click({ position: { x: 20, y: 30 } }); // select it
  // The playhead to 6 s from the ruler, by keyboard: Home, then 12 grid steps of 0.5 s (120 BPM).
  // (A click at a computed lane position here was flaky on CI.)
  await ruler.focus();
  await page.keyboard.press("Home");
  for (let i = 0; i < 12; i++) await page.keyboard.press("ArrowRight");
  await expect(ruler).toHaveAttribute("aria-valuetext", "00:06");
  await page.keyboard.press("s");
  await expect(clips).toHaveCount(4);

  // Move the right half 2 s later: four grid steps by keyboard (a mouse drag here landed at
  // 7, 7.5 or 8 s from run to run), then trim its end with the mouse.
  const right = clips.nth(1);
  await right.focus();
  for (let i = 0; i < 4; i++) await page.keyboard.press("ArrowRight");
  await expect.poll(async () => (await page.getByTestId("clip").nth(1).getAttribute("aria-label")) ?? "").toContain("00:08.000");
  await page.getByRole("button", { name: "Zoom out" }).click(); // the moved clip now ends past the screen's edge
  const trimmed = page.getByTestId("clip").nth(1).getByTestId("trim-right");
  const t = (await trimmed.boundingBox())!;
  const zoomed = ((await page.getByTestId("clip").nth(1).boundingBox())!.width) / 18; // px per second now
  await page.mouse.move(t.x + 3, t.y + t.height / 2);
  await page.mouse.down();
  await page.mouse.move(t.x + 3 - 4 * zoomed, t.y + t.height / 2, { steps: 8 });
  await page.mouse.up();
  await page.screenshot({ path: `${SHOTS}/02-edited.png` });

  await expect(page.getByTestId("save-state")).toHaveText("Saved", { timeout: 10_000 });
  type D = { tracks: { name: string; clips: { start: number; offset: number; duration: number }[] }[] };
  const vox = (d: D) => d.tracks.find((x) => x.name === "AI Vocals")!.clips;
  const edited = vox(api.saves.at(-1) as D);
  expect(edited).toHaveLength(2);
  expect(edited[1].start).toBeCloseTo(8, 0); // 6 s + 2 s
  expect(edited[1].offset).toBeCloseTo(6, 0); // still the audio from 6 s in
  expect(edited[1].duration).toBeCloseTo(14, 0); // 18 s, then 4 s trimmed off

  // Undo the trim and the move, redo the move.
  await page.getByTestId("undo").click();
  await page.getByTestId("undo").click();
  await page.getByTestId("redo").click();
  // The saved document after the redo (the indicator can still read "Saved" from before for a
  // moment, so wait for the save itself).
  await expect.poll(() => { const v = vox(api.saves.at(-1) as D); return [v[1]?.start, v[1]?.duration].map((x) => Math.round(x ?? -1)); }, { timeout: 10_000 }).toEqual([8, 18]);

  // Reopen: the same arrangement from the server.
  await page.reload();
  await expect(page.getByTestId("clip")).toHaveCount(4);
  const reopened = await page.getByTestId("clip").evaluateAll((els) => els.map((e) => e.getAttribute("aria-label")));
  expect(reopened.some((l) => l?.includes("00:08.000"))).toBe(true);
});

test("records a take from the fake microphone onto its own track", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  await page.getByTestId("open-record").click();
  await expect(page.getByTestId("record-panel")).toBeVisible();
  await page.getByTestId("mic-on").click();
  await expect(page.getByTestId("rec-start")).toBeVisible();
  await page.getByLabel("Count-in").selectOption("0");
  await page.getByTestId("rec-start").click();
  await expect(page.getByTestId("record-timer")).toBeVisible();
  await page.waitForTimeout(2500);
  await page.screenshot({ path: `${SHOTS}/03-recording.png` });
  await page.getByTestId("rec-stop").click();
  await expect(page.getByTestId("takes").getByText("Take 1")).toBeVisible({ timeout: 15_000 });
  expect(api.uploads).toHaveLength(1);
  expect(api.uploads[0].subarray(0, 4).toString()).toBe("RIFF");
  await expect(page.getByTestId("track-header").filter({ hasText: "Take 1" })).toBeVisible();
  await expect(page.getByTestId("save-state")).toHaveText("Saved", { timeout: 10_000 });
  const saved = api.saves.at(-1) as { tracks: { name: string; clips: { take: number | null; duration: number; start: number }[] }[] };
  const take = saved.tracks.find((t) => t.name === "Take 1")!.clips[0];
  expect(take.take).toBe(1);
  expect(take.duration).toBeGreaterThan(1.5);
  expect(take.start).toBeGreaterThanOrEqual(0);
  await page.screenshot({ path: `${SHOTS}/04-take.png` });
});

test("right-click a vocal clip: processing creates a version to compare; export renders on the server", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  await page.getByTestId("clip").first().click({ button: "right", position: { x: 40, y: 30 } });
  const menu = page.getByTestId("context-menu");
  for (const item of ["Clean vocals", "Enhance vocals", "AI Mix vocal with instrumental", "AI Master recording", "Apply effects…", "Fade in (0.5 s)"]) await expect(menu.getByRole("menuitem", { name: item })).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/05-menu.png` });
  // Choosing it in the menu runs it (once): no second click, which would rightly make a second version.
  await menu.getByRole("menuitem", { name: "Enhance vocals" }).click();
  await expect(page.getByTestId("versions").getByText("Enhance vocals (DSP)")).toHaveCount(1, { timeout: 15_000 });
  await page.waitForTimeout(500);
  await expect(page.getByTestId("versions").getByText("Enhance vocals (DSP)")).toHaveCount(1);
  await expect(page.getByLabel("Processing intensity")).toBeVisible();
  expect(api.jobs.at(-1)).toMatchObject({ kind: "process", params: { operation: "enhance" } });
  await page.screenshot({ path: `${SHOTS}/06-processed.png` });

  await page.getByTestId("export").click();
  await page.getByTestId("export-go").click();
  await expect(page.getByTestId("export-files").getByText("Full mix (WAV)")).toBeVisible();
  expect(api.jobs.at(-1)).toMatchObject({ kind: "export", params: { format: "wav" } });
});
