/**
 * Screenshots of every screen at several widths (D-127), against the bench API.
 *
 *   node scripts/screens.mjs SONG_ID OUT_DIR [--web http://localhost:3200] [--widths 1280,1440,1920]
 *
 * Saves OUT_DIR/<screen>-<width>.png, full page, after the page settles. Prints console errors
 * and page errors per screen, so a blank or broken screen shows up in the log too.
 */
import { chromium } from "@playwright/test";
import { mkdirSync } from "node:fs";

const args = process.argv.slice(2);
const [song, out] = args;
const opt = (name, def) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : def;
};
const WEB = opt("web", "http://localhost:3200");
const widths = opt("widths", "1280,1440,1920").split(",").map(Number);
const only = opt("only", "");
if (!song || !out) {
  console.error(
    "usage: node scripts/screens.mjs SONG_ID OUT_DIR [--web URL] [--widths a,b,c] [--only name]",
  );
  process.exit(2);
}
mkdirSync(out, { recursive: true });

const screens = [
  ["library", "/library"],
  ["create", "/create"],
  ["song", `/songs/${song}`],
  ["ideas", `/songs/${song}/ideas`],
  ["studio", `/songs/${song}/studio`],
  ["studio-edits", `/songs/${song}/studio/edits`],
  ["storage", "/storage"],
  ["billing", "/billing"],
  ["sign-in", "/sign-in"],
  ["not-found", "/songs/00000000-0000-4000-8000-000000000000"],
].filter(([name]) => !only || only.split(",").includes(name));

const browser = await chromium.launch();
for (const w of widths) {
  const page = await browser.newPage({
    viewport: { width: w, height: Math.round(w * 0.5625) },
  });
  const problems = [];
  page.on(
    "console",
    (m) =>
      m.type() === "error" &&
      problems.push(`console: ${m.text().slice(0, 160)}`),
  );
  page.on("pageerror", (e) =>
    problems.push(`pageerror: ${e.message.slice(0, 160)}`),
  );
  for (const [name, path] of screens) {
    problems.length = 0;
    await page
      .goto(`${WEB}${path}`, { waitUntil: "networkidle", timeout: 120_000 })
      .catch(() => {});
    await page.waitForTimeout(name === "studio" ? 4000 : 1500);
    await page.screenshot({
      path: `${out}/${name}-${w}.png`,
      fullPage: name !== "studio",
    });
    console.log(
      `${name}-${w}${problems.length ? `: ${problems.join(" | ")}` : ""}`,
    );
  }
  await page.close();
}
await browser.close();
