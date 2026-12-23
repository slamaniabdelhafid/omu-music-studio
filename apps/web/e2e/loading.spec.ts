import { expect, test } from "@playwright/test";
import { API, FakeApi, SONG_ID } from "./fake-api";

/** Loading (D-130) and the clip-name bleed (owner's finding 6). */

test("a clip still loading looks like it, and Play pressed meanwhile starts sounding when the audio arrives", async ({ page }) => {
  const api = new FakeApi();
  await api.install(page);
  // Hold every audio file until released: the Studio opens with nothing downloaded.
  let release: () => void = () => {};
  const gate = new Promise<void>((r) => (release = r));
  await page.route(`${API}/files/**`, async (route) => {
    await gate;
    await route.fallback();
  });
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  const first = page.getByTestId("clip").first();
  await expect(first).toHaveAttribute("data-loading", /waiting|loading/);
  await expect(first).toHaveAttribute("aria-busy", "true");
  await expect(page.getByTestId("audio-loading")).toContainText("Loading audio");

  await page.getByTestId("play").click(); // nothing has arrived yet
  release();
  await expect(page.getByTestId("audio-loading")).toHaveCount(0, { timeout: 30_000 });
  await expect(first).not.toHaveAttribute("data-loading");
  // The transport kept running and the tracks joined in: the master meter shows sound.
  await expect
    .poll(async () => parseFloat((await page.getByTestId("master-meter").getAttribute("style"))?.match(/height:\s*([\d.]+)%/)?.[1] ?? "0"), { timeout: 10_000 })
    .toBeGreaterThan(0);
});

test("clip names never draw over the track headers, however the timeline is scrolled", async ({ page }) => {
  const api = new FakeApi();
  await api.install(page);
  await page.setViewportSize({ width: 1910, height: 1000 });
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("audio-loading")).toHaveCount(0, { timeout: 30_000 });
  for (let i = 0; i < 3; i++) await page.getByRole("button", { name: "Zoom in" }).click();
  const lane = (await page.getByTestId("lane").first().boundingBox())!;
  await page.mouse.move(lane.x + 300, lane.y + 40);
  await page.keyboard.down("Shift");
  await page.mouse.wheel(0, 60); // a few seconds right: the clips now start left of the view
  await page.keyboard.up("Shift");
  const clip = page.getByTestId("clip").first();
  // It does start left of the visible lanes (once the scroll has been drawn).
  await expect.poll(async () => (await clip.boundingBox())!.x).toBeLessThan(lane.x);
  // What is drawn at the header column is the header, not the clip.
  const header = (await page.getByTestId("track-header").first().boundingBox())!;
  const hit = await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.closest('[data-testid="track-header"], [data-testid="clip"]')?.getAttribute("data-testid"), [header.x + header.width - 30, header.y + 20]);
  expect(hit).toBe("track-header");
  // The clip's name sits at the visible left edge of the lanes, whole.
  const name = (await clip.getByText("AI Vocals", { exact: true }).boundingBox())!;
  expect(name.x).toBeGreaterThanOrEqual(lane.x);
});

test("waveforms come from the server's peaks and audio from the light previews (D-130)", async ({ page }) => {
  const api = new FakeApi();
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect.poll(() => api.previewsServed, { timeout: 30_000 }).toBe(3);
  expect(api.peaksServed).toBe(3);
  await expect(page.getByTestId("clip").first()).not.toHaveAttribute("data-loading", /.*/, { timeout: 30_000 });
});

test("a song with only mock stems says so and offers Separate stems (D-129)", async ({ page }) => {
  const api = new FakeApi({ mockStems: true });
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByText(/no real stems yet/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Separate stems" })).toBeDisabled();
});
