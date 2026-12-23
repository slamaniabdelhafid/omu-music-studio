import { expect, test, type Page } from "@playwright/test";
import { FakeApi, SONG_ID } from "./fake-api";

async function open(page: Page, api: FakeApi) {
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByText("Loading audio")).toHaveCount(0, { timeout: 30_000 });
}

test("a clip is reachable and editable by keyboard", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  const drums = page.getByTestId("clip").nth(1);
  await drums.focus();
  await page.keyboard.press("ArrowRight"); // one grid step: a quarter note at 120 BPM
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowDown"); // onto the next track
  await expect(page.getByTestId("save-state")).toHaveText("Saved", { timeout: 10_000 });
  type D = { tracks: { name: string; clips: { id: string; start: number }[] }[] };
  const saved = api.saves.at(-1) as D;
  const moved = saved.tracks.find((t) => t.name === "Original mix")!.clips.find((c) => c.id === "cd")!;
  expect(moved.start).toBeCloseTo(1.0, 3);
  await expect(page.locator('[data-clip-id="cd"]')).toBeFocused();
  await page.keyboard.press("Enter");
  const menu = page.getByTestId("context-menu");
  await expect(menu).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await expect(menu.getByRole("menuitem").nth(1)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
});

test("the mixer resizes", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  const before = (await page.getByTestId("mixer").boundingBox())!.height;
  const bar = (await page.getByTestId("mixer-resize").boundingBox())!;
  await page.mouse.move(bar.x + 200, bar.y + 2);
  await page.mouse.down();
  await page.mouse.move(bar.x + 200, bar.y - 120, { steps: 6 });
  await page.mouse.up();
  const after = (await page.getByTestId("mixer").boundingBox())!.height;
  expect(after).toBeGreaterThan(before + 80);
});

for (const width of [1280, 1920]) {
  test(`no overflow at ${width} px, screenshot`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 1080 });
    const api = new FakeApi();
    await open(page, api);
    const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(over).toBeLessThanOrEqual(0);
    // Nothing in the toolbar spills out of it.
    const spill = await page.evaluate(() => {
      const bar = document.querySelector("header")!;
      return [...bar.querySelectorAll("*")].filter((el) => el.getBoundingClientRect().right > bar.getBoundingClientRect().right + 1).length;
    });
    expect(spill).toBe(0);
    // The song title isn't covered by the transport (it was at 1280 px).
    const covered = await page.getByTestId("song-title").evaluate((el) => {
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + 8, r.top + r.height / 2);
      return !el.contains(hit);
    });
    expect(covered).toBe(false);
    await page.screenshot({ path: `e2e/screenshots/polish-${width}.png` });
    await page.getByTestId("open-record").click();
    await page.screenshot({ path: `e2e/screenshots/polish-${width}-record.png` });
  });
}
