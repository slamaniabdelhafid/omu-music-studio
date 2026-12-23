import { expect, test } from "@playwright/test";
import { FakeApi, SONG_ID } from "./fake-api";

/** The effects panel shows every card whole (its note included), and the user guide is served. */

for (const [w, h] of [
  [1280, 800],
  [1920, 1080],
] as const) {
  test(`at ${w} px every effect card, its note included, can be read whole`, async ({ page }) => {
    await page.setViewportSize({ width: w, height: h });
    await new FakeApi().install(page);
    await page.goto(`/songs/${SONG_ID}/studio`);
    await expect(page.getByTestId("clip").first()).toBeVisible();
    await page.getByRole("button", { name: "Effects on AI Vocals" }).click();
    for (const name of ["Equalizer", "Compressor", "De-esser", "Noise gate", "Chorus", "Delay", "Reverb", "Limiter"]) {
      await page.getByRole("button", { name: "+ Add effect" }).click();
      await page.getByRole("menuitem", { name, exact: true }).click();
    }
    const list = page.getByTestId("effects");
    const cards = list.locator(":scope > div");
    await expect(cards).toHaveCount(8);
    // The scrolling area itself fits inside the section that clips it, and really scrolls: what
    // doesn't fit is reached by scrolling, not hidden. (Playwright can scroll a clipped box a person
    // can't, so the section must never have been scrolled.)
    const section = page.locator('section[aria-label="Effects"]');
    const sb = (await section.boundingBox())!;
    const lb0 = (await list.boundingBox())!;
    expect(lb0.y + lb0.height).toBeLessThanOrEqual(sb.y + sb.height + 1);
    expect(await list.evaluate((el) => getComputedStyle(el).overflowY)).toMatch(/auto|scroll/);
    for (let i = 0; i < 8; i++) {
      const card = cards.nth(i);
      const last = card.locator("p, label").last(); // the note, or the last control
      await last.scrollIntoViewIfNeeded();
      const lb = (await page.locator("section[aria-label=\"Effects\"]").boundingBox())!; // what clips the cards
      const b = (await last.boundingBox())!;
      // Inside the scroll area's visible box: nothing is cut off at the bottom.
      expect(b.y + b.height, `card ${i + 1}`).toBeLessThanOrEqual(lb.y + lb.height + 1);
      expect(b.y).toBeGreaterThanOrEqual(lb.y - 1);
      expect(await section.evaluate((el) => el.scrollTop + el.scrollLeft)).toBe(0);
    }
  });
}

test("the User guide link opens the PDF, which the app serves", async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 }); // the button shows from 1536 px; below, the ? dialog links to it
  await new FakeApi().install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  const link = page.getByTestId("guide");
  await expect(link).toHaveAttribute("href", "/guide/OMU-Studio-Guide.pdf");
  await expect(link).toHaveAttribute("target", "_blank");
  const r = await page.request.get("/guide/OMU-Studio-Guide.pdf");
  expect(r.status()).toBe(200);
  expect(r.headers()["content-type"]).toContain("pdf");
  expect((await r.body()).subarray(0, 5).toString()).toBe("%PDF-");
  // The shortcuts dialog links to it too.
  await page.getByTestId("help").click();
  await expect(page.getByRole("link", { name: "the user guide (PDF)" })).toHaveAttribute("href", "/guide/OMU-Studio-Guide.pdf");
});
