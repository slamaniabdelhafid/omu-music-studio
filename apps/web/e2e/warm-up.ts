import { chromium, type FullConfig } from "@playwright/test";

/**
 * Warm-up before the browser tests (D-190). The first page a fresh `next dev` serves can take far
 * longer than later ones: one measured start compiled /library for 35.9 s (later starts with no
 * compile cache took 4-5 s, warm loads about 1 s), and the first test of the run (the library
 * contrast check) then timed out. Each page the tests open first is loaded once here, in a real
 * browser so its client code compiles too, and the time is printed: a slow start shows in the
 * output instead of failing whichever test happens to come first. No test, timeout or limit
 * changes. Nothing here talks to the API; ports 3000 and 8000 (the tunnel) are blocked.
 */
const PAGES = [
  "/dev/preview/library?state=ready",
  "/dev/preview/create?state=ready",
  "/dev/preview/song?state=ready",
  "/dev/preview/billing?state=pro",
  "/dev/preview/studio?state=edited",
];

export default async function warmUp(config: FullConfig) {
  const baseURL = config.projects[0]?.use.baseURL ?? "http://localhost:3100";
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.route(/^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]):(3000|8000)\b/, (r) => r.abort());
    for (const path of PAGES) {
      const t0 = Date.now();
      try {
        await page.goto(new URL(path, baseURL).toString(), { timeout: 180_000 });
        await page.getByRole("heading").first().waitFor({ timeout: 180_000 });
        console.log(`warm-up: ${path} ready in ${((Date.now() - t0) / 1000).toFixed(1)} s`);
      } catch (e) {
        // Not a test: say so and go on; the tests themselves still decide.
        console.log(`warm-up: ${path} NOT ready after ${((Date.now() - t0) / 1000).toFixed(1)} s: ${String(e).split("\n")[0]}`);
      }
    }
  } finally {
    await browser.close();
  }
}
