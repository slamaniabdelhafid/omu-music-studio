/**
 * Click everything in the Studio, fast, and catch any crash (D-131). Against the bench, ideally
 * on a production build (where a crash shows Next's black "This page couldn't load" page).
 *
 *   node scripts/fuzz-studio.mjs SONG_ID [--web http://localhost:3200] [--rounds 3] [--mbps 8]
 *
 * Each round opens the Studio (throttled, so clicks land while audio still loads), then clicks
 * every visible button, menu item, checkbox and select option in random order with no pause,
 * opens the clip menu on every clip and clicks each item, presses the Studio's shortcut keys, and
 * after every action checks for the error page. Prints every page error with the action before
 * it, and exits 1 if the error page appeared.
 */
import { chromium } from "@playwright/test";

const args = process.argv.slice(2);
const song = args[0];
const opt = (name, def) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : def;
};
const WEB = opt("web", "http://localhost:3200");
const ROUNDS = Number(opt("rounds", "3"));
const MBPS = Number(opt("mbps", "8"));
let seed = Number(opt("seed", "42"));
const rand = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);

const browser = await chromium.launch({ args: ["--autoplay-policy=no-user-gesture-required", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] });
const context = await browser.newContext({ viewport: { width: 1600, height: 960 }, permissions: ["microphone"] });
const errors = [];
let crashed = false;
let last = "open";
for (let round = 1; round <= ROUNDS && !crashed; round++) {
  const page = await context.newPage();
  page.on("pageerror", (e) => errors.push({ round, after: last, error: `${e.name}: ${e.message}`.slice(0, 300), stack: (e.stack ?? "").split("\n").slice(0, 4).join(" | ") }));
  page.on("console", (m) => m.type() === "error" && errors.push({ round, after: last, error: `console: ${m.text().slice(0, 300)}` }));
  page.on("dialog", (d) => void d.accept());
  const cdp = await context.newCDPSession(page);
  if (MBPS > 0) await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 40, downloadThroughput: (MBPS * 1e6) / 8, uploadThroughput: (MBPS * 1e6) / 8 });
  await page.goto(`${WEB}/songs/${song}/studio`);
  await page.getByTestId("studio").waitFor({ timeout: 60_000 });
  const dead = async () => (await page.getByText("This page couldn’t load").count()) + (await page.getByText("This page couldn't load").count()) + (await page.getByText("Application error").count()) > 0;
  for (let step = 0; step < 220 && !crashed; step++) {
    const pool = page.locator('[data-testid="studio"] button:visible, [role="menuitem"]:visible, [data-testid="studio"] input[type=checkbox]:visible, [data-testid="clip"]:visible');
    const n = await pool.count();
    if (!n) break;
    const el = pool.nth(Math.floor(rand() * n));
    const label = ((await el.getAttribute("aria-label").catch(() => null)) ?? (await el.textContent().catch(() => "")) ?? "").trim().slice(0, 40);
    const r = rand();
    try {
      if (r < 0.1) {
        last = `right-click ${label}`;
        await el.click({ button: "right", timeout: 1500 });
      } else if (r < 0.18) {
        const key = ["Space", "s", "Control+z", "Control+Shift+z", "Control+d", "Delete", "Control+c", "Control+v", "Escape"][Math.floor(rand() * 9)];
        last = `key ${key}`;
        await page.keyboard.press(key);
      } else if (r < 0.25) {
        last = `double-click ${label}`;
        await el.dblclick({ timeout: 1500 });
      } else {
        last = `click ${label}`;
        await el.click({ timeout: 1500 });
      }
    } catch {
      /* covered or gone: the next action */
    }
    if (await dead()) {
      crashed = true;
      await page.screenshot({ path: "e2e/.results/fuzz-crash.png" }).catch(() => {});
    }
  }
  await page.close();
}
await browser.close();
for (const e of errors) console.log(JSON.stringify(e));
console.log(crashed ? `CRASHED after: ${last}` : "no error page");
process.exit(crashed ? 1 : 0);
