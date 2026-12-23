import { expect, test, type Page } from "@playwright/test";
import { contrastIssues, overflow, unnamedControls } from "./a11y";
import { FakeApi, SONG_ID } from "./fake-api";

/**
 * Accessibility and responsiveness (Phase 5, D-137): WCAG AA text contrast, a name on every
 * control, a visible keyboard focus, and layouts from 1280 to 2560 px wide and on a tablet with
 * nothing sticking out sideways. Shell screens use the /dev/preview sample pages (no API); the
 * Studio uses the fake API.
 */

const SCREENS: [string, string][] = [
  ["library", "/dev/preview/library?state=ready"],
  ["library-empty", "/dev/preview/library?state=empty"],
  ["create", "/dev/preview/create?state=ready"],
  ["song", "/dev/preview/song?state=ready"],
  ["song-failed", "/dev/preview/song?state=failed"],
  ["billing", "/dev/preview/billing?state=pro"],
  ["mix-by-chat", "/dev/preview/studio?state=edited"],
];

async function studio(page: Page) {
  await new FakeApi().install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByTestId("audio-loading")).toHaveCount(0, { timeout: 30_000 });
}

for (const [name, path] of SCREENS) {
  test(`${name}: AA contrast, every control named`, async ({ page }) => {
    // The first visit of a development route compiles it and may reload once.
    await page.goto(path).catch(() => page.goto(path));
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(600); // entrance animations settle
    // It rendered (a heading), and it isn't an error page.
    await expect(page.getByRole("heading").first()).toBeVisible();
    await expect(page.getByText(/couldn.t load|stopped working|Application error/i)).toHaveCount(0);
    expect(await contrastIssues(page)).toEqual([]);
    expect(await unnamedControls(page)).toEqual([]);
  });
}

test("Studio: AA contrast, every control named, also with the record panel and the mixer's effects", async ({ page }) => {
  await studio(page);
  expect(await contrastIssues(page)).toEqual([]);
  expect(await unnamedControls(page)).toEqual([]);
  await page.getByTestId("open-record").click();
  await page.getByTestId("mic-on").click();
  expect(await contrastIssues(page)).toEqual([]);
  expect(await unnamedControls(page)).toEqual([]);
});

test("Studio: the keyboard reaches the main controls in order, and focus is always visible", async ({ page }) => {
  await studio(page);
  await page.locator("body").press("Tab");
  const seen: string[] = [];
  for (let i = 0; i < 40; i++) {
    const f = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      if (!el || el === document.body) return null;
      const cs = getComputedStyle(el);
      const ring = cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) >= 1 ? "outline" : cs.boxShadow !== "none" ? "shadow" : "none";
      return { name: el.getAttribute("aria-label") ?? el.getAttribute("data-testid") ?? el.textContent?.trim().slice(0, 30) ?? el.tagName, ring };
    });
    if (f) {
      expect(f.ring, `focus on “${f.name}” is not visible`).not.toBe("none");
      seen.push(f.name);
    }
    await page.keyboard.press("Tab");
  }
  // The transport, then the tools, then the tracks: in reading order.
  const at = (n: string) => seen.findIndex((s) => s.toLowerCase().includes(n));
  expect(at("back to the song")).toBeGreaterThanOrEqual(0);
  expect(at("play")).toBeGreaterThan(at("back to the song"));
  expect(at("export")).toBeGreaterThan(at("play"));
  expect(seen.some((s) => s.includes("Mute"))).toBe(true);
});

for (const [w, h] of [
  [1280, 800],
  [1440, 900],
  [1920, 1080],
  [2560, 1440],
  [1024, 768], // a tablet, landscape
] as const) {
  test(`layout at ${w}×${h}: nothing sticks out sideways (Studio and screens)`, async ({ page }) => {
    await page.setViewportSize({ width: w, height: h });
    await studio(page);
    expect(await overflow(page)).toEqual({ page: 0, elements: [] });
    await page.screenshot({ path: `e2e/screenshots/layout-studio-${w}.png` });
    // The toolbar's main actions stay on screen.
    for (const id of ["play", "record", "export"]) {
      const b = (await page.getByTestId(id).boundingBox())!;
      expect(b.x + b.width).toBeLessThanOrEqual(w);
    }
    for (const [, path] of SCREENS.slice(0, 4)) {
      await page.goto(path);
      await page.waitForLoadState("networkidle");
      expect(await overflow(page), path).toEqual({ page: 0, elements: [] });
      if (path.includes("library?state=ready")) await page.screenshot({ path: `e2e/screenshots/layout-library-${w}.png` });
    }
  });
}
