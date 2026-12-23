import { expect, test, type Page } from "@playwright/test";
import { FakeApi, SONG_ID } from "./fake-api";
import { musicWav } from "./music";

/**
 * Screenshots for the OMU Studio guide (docs/studio/OMU-Studio-Guide.md). Not a test: it runs
 * only when asked, OMU_GUIDE=1 npx playwright test e2e/guide-shots.spec.ts, and writes JPEGs to
 * docs/studio/guide/img/. The Studio is the real app against the in-memory fake API, with music
 * instead of test tones so the waveforms look like a song. Numbered callouts are drawn on top
 * of the page just before each shot.
 */

const OUT = "../../docs/studio/guide/img";
test.skip(!process.env.OMU_GUIDE, "set OMU_GUIDE=1 to make the guide's screenshots");
test.use({ viewport: { width: 1600, height: 900 }, deviceScaleFactor: 1.25 });

type Mark = { n: number; sel?: string; box?: { x: number; y: number }; at?: "tl" | "tr" | "c" | "l" | "r" | "b" };

async function marks(page: Page, list: Mark[]) {
  const pts: { n: number; x: number; y: number }[] = [];
  for (const m of list) {
    let x = 0;
    let y = 0;
    if (m.box) ({ x, y } = m.box);
    else {
      const b = await page.locator(m.sel!).first().boundingBox();
      if (!b) throw new Error(`no element for callout ${m.n}: ${m.sel}`);
      const at = m.at ?? "c";
      x = at === "tl" || at === "l" ? b.x : at === "tr" || at === "r" ? b.x + b.width : b.x + b.width / 2;
      y = at === "tl" || at === "tr" ? b.y : at === "b" ? b.y + b.height : b.y + b.height / 2;
    }
    pts.push({ n: m.n, x, y });
  }
  await page.evaluate((pts) => {
    const layer = document.createElement("div");
    layer.id = "guide-marks";
    layer.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:2147483647";
    for (const p of pts) {
      const d = document.createElement("div");
      d.textContent = String(p.n);
      d.style.cssText = `position:absolute;left:${p.x - 13}px;top:${p.y - 13}px;width:26px;height:26px;border-radius:50%;background:#ffd400;color:#000;font:700 14px/26px Inter,system-ui,sans-serif;text-align:center;box-shadow:0 0 0 2px #000,0 2px 8px rgba(0,0,0,.6)`;
      layer.appendChild(d);
    }
    document.body.appendChild(layer);
  }, pts);
}

async function clear(page: Page) {
  await page.evaluate(() => document.getElementById("guide-marks")?.remove());
}

async function shot(page: Page, name: string, clip?: { x: number; y: number; width: number; height: number }) {
  await page.screenshot({ path: `${OUT}/${name}.jpg`, type: "jpeg", quality: 85, clip });
  await clear(page);
}

function studioApi(opts: { mockStems?: boolean } = {}) {
  const api = new FakeApi(opts);
  // Music instead of test tones (the Original mix louder than the stems, as in a real song).
  const ids = [...api.assets.keys()];
  ids.forEach((id, i) => api.audio.set(id, musicWav(24, 48000, i === 2 ? 0.9 : 0.5)));
  return api;
}

async function open(page: Page, api: FakeApi, hint = false) {
  if (!hint) await page.addInitScript(() => localStorage.setItem("omu.studio.hint.v1", "seen"));
  await page.addStyleTag({ content: "nextjs-portal{display:none!important}" }).catch(() => {});
  await page.addInitScript(() => {
    const s = document.createElement("style");
    s.textContent = "nextjs-portal{display:none!important}";
    document.addEventListener("DOMContentLoaded", () => document.head.appendChild(s));
  });
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByTestId("clip").first()).not.toHaveAttribute("data-loading", /.*/, { timeout: 30_000 });
  await page.waitForTimeout(500);
}

const box = async (page: Page, sel: string) => (await page.locator(sel).first().boundingBox())!;

test("guide screenshots", async ({ page }) => {
  test.setTimeout(300_000);
  // 1. The whole screen, with the first-time tips.
  let api = studioApi();
  await open(page, api, true);
  await shot(page, "01-first-open");

  // 2. The tour: the whole Studio, numbered.
  await page.getByRole("button", { name: "Dismiss the tips" }).click();
  await page.getByTestId("ruler").focus();
  for (let i = 0; i < 16; i++) await page.keyboard.press("ArrowRight"); // the playhead at 8 s
  await page.getByTestId("studio").focus();
  await marks(page, [
    { n: 1, sel: "header", at: "l", box: undefined },
    { n: 2, sel: '[data-testid="play"]', at: "tl" },
    { n: 3, sel: '[data-testid="position"]', at: "tr" },
    { n: 4, sel: '[data-testid="export"]', at: "tl" },
    { n: 5, sel: '[data-testid="open-record"]', at: "tl" },
    { n: 6, sel: '[data-testid="track-header"]', at: "tr" },
    { n: 7, sel: '[data-testid="ruler"]', at: "c" },
    { n: 8, sel: '[data-testid="clip"]', at: "c" },
    { n: 9, sel: '[data-testid="playhead"]', at: "b" },
    { n: 10, sel: '[data-testid="mixer-strip"]', at: "tr" },
    { n: 11, sel: 'section[aria-label="Effects"]', at: "tl" },
    { n: 12, sel: 'section[aria-label="Master"]', at: "tl" },
  ]);
  await shot(page, "02-tour");

  // 3. The top bar, close up.
  const hdr = await box(page, "header");
  await marks(page, [
    { n: 1, sel: 'a[aria-label="Back to the song"]' },
    { n: 2, sel: '[data-testid="song-title"]', at: "r" },
    { n: 3, sel: 'button[aria-label="Back to start"]', at: "tl" },
    { n: 4, sel: '[data-testid="play"]', at: "tl" },
    { n: 5, sel: '[data-testid="stop"]', at: "tl" },
    { n: 6, sel: '[data-testid="record"]', at: "tl" },
    { n: 7, sel: '[data-testid="loop"]', at: "tl" },
    { n: 8, sel: '[data-testid="position"]', at: "tr" },
    { n: 9, sel: 'input[aria-label="Master volume"]', at: "tl" },
    { n: 10, sel: '[data-testid="undo"]', at: "tl" },
    { n: 11, sel: 'button[aria-label="Zoom in"]', at: "tl" },
    { n: 12, sel: '[data-testid="save"]', at: "tl" },
    { n: 13, sel: '[data-testid="help"]', at: "tl" },
    { n: 14, sel: '[data-testid="guide"]', at: "tl" },
    { n: 15, sel: '[data-testid="settings"]', at: "tl" },
    { n: 16, sel: '[data-testid="export"]', at: "tl" },
  ]);
  await shot(page, "03-toolbar", { x: hdr.x, y: 0, width: hdr.width, height: hdr.height + 52 });

  // 4. A track header and its clip.
  const th = await box(page, '[data-testid="track-header"]');
  await marks(page, [
    { n: 1, box: { x: th.x + 26, y: th.y + 42 } },
    { n: 2, box: { x: th.x + 80, y: th.y + 20 } },
    { n: 3, sel: 'button[aria-label="AI Vocals menu"]', at: "r" },
    { n: 4, sel: 'button[aria-label="Mute AI Vocals"]', at: "tl" },
    { n: 5, sel: 'button[aria-label="Solo AI Vocals"]', at: "tl" },
    { n: 6, sel: 'input[aria-label="AI Vocals volume"]', at: "tl" },
    { n: 7, sel: 'input[aria-label="AI Vocals pan"]', at: "tr" },
    { n: 8, box: { x: th.x + 150, y: th.y + th.height - 6 } },
  ]);
  await shot(page, "04-track-header", { x: th.x - 4, y: th.y - 40, width: 760, height: th.height * 2 + 50 });

  // 5. The clip menu (right-click).
  await page.getByTestId("clip").first().click({ button: "right", position: { x: 200, y: 40 } });
  await page.waitForTimeout(300);
  await shot(page, "05-clip-menu");
  await page.keyboard.press("Escape");

  // 6. The clip panel, with a processed version to compare (the mixer folded away for room).
  await page.getByRole("button", { name: "Mixer", exact: true }).click();
  await page.getByTestId("clip").first().click({ button: "right", position: { x: 200, y: 40 } });
  await page.getByTestId("context-menu").getByRole("menuitem", { name: /Enhance vocals/ }).click();
  await expect(page.getByTestId("versions").getByText("Enhance vocals (DSP)")).toBeVisible({ timeout: 15_000 });
  const cp = await box(page, '[data-testid="clip-panel"]');
  await marks(page, [
    { n: 1, sel: 'input[aria-label="Clip name"]', at: "tl" },
    { n: 2, sel: 'input[aria-label="Clip volume"]', at: "tl" },
    { n: 3, sel: 'input[aria-label="Fade in"]', at: "tl" },
    { n: 4, sel: '[data-testid="process-clean"]', at: "tl" },
    { n: 5, sel: '[data-testid="versions"]', at: "tl" },
    { n: 6, sel: 'input[aria-label="Processing intensity"]', at: "tl" },
  ]);
  await shot(page, "06-clip-panel", { x: cp.x - 20, y: 60, width: cp.width + 20, height: 840 });
  await page.getByTestId("clip-panel").getByRole("button", { name: "Close" }).click();
  await page.getByRole("button", { name: "Mixer", exact: true }).click();

  // 7. The mixer with effects on a vocal (the notes under the cards whole, D fix).
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.reload(); // the mixer's starting height follows the window
  await expect(page.getByTestId("clip").first()).not.toHaveAttribute("data-loading", /.*/, { timeout: 30_000 });
  await page.waitForTimeout(400);
  await page.getByRole("button", { name: "Effects on AI Vocals" }).click();
  for (const name of ["Equalizer", "Compressor", "De-esser", "Reverb"]) {
    await page.getByRole("button", { name: "+ Add effect" }).click();
    await page.getByRole("menuitem", { name, exact: true }).click();
  }
  await page.waitForTimeout(400);
  const mx = await box(page, '[data-testid="mixer"]');
  await marks(page, [
    { n: 1, sel: '[data-testid="mixer-strip"]', at: "tl" },
    { n: 2, sel: 'input[aria-label="AI Vocals pan (mixer)"]', at: "r" },
    { n: 3, sel: 'input[aria-label="AI Vocals fader"]', at: "r" },
    { n: 4, sel: 'button[aria-label="Mute AI Vocals (mixer)"]', at: "tl" },
    { n: 5, sel: 'button[aria-label^="Effects on AI Vocals"]', at: "l" },
    { n: 6, sel: 'canvas[aria-label="Equalizer curve"]', at: "tl" },
    { n: 7, sel: '[data-testid="effects"]', at: "tl" },
    { n: 8, sel: 'input[aria-label="Master fader"]', at: "r" },
    { n: 9, sel: 'section[aria-label="Master"] button', at: "l" },
  ]);
  await shot(page, "07-mixer", { x: mx.x, y: mx.y - 30, width: mx.width, height: mx.height + 30 });
  await page.setViewportSize({ width: 1600, height: 900 });

  // 8. Settings: the recording offset.
  await page.getByTestId("settings").click();
  const st = await box(page, 'aside[aria-label="Settings"]');
  await shot(page, "08-settings", { x: st.x - 10, y: 60, width: st.width + 10, height: 330 });
  await page.getByTestId("settings").click();

  // 9. The shortcuts.
  await page.getByTestId("help").click();
  await page.waitForTimeout(300);
  const dl = await box(page, "dialog");
  await shot(page, "09-shortcuts", { x: dl.x - 10, y: dl.y - 10, width: dl.width + 20, height: dl.height + 20 });
  await page.keyboard.press("Escape");

  // 10-12. Recording: the panel, live, then the take (mixer folded; the fake microphone's test
  // tone is loud, so the input gain goes down first, as the guide tells people to do).
  await page.getByRole("button", { name: "Mixer", exact: true }).click();
  await page.getByTestId("open-record").click();
  await page.getByTestId("mic-on").click();
  await expect(page.getByTestId("rec-start")).toBeVisible();
  await page.locator("aside[aria-label='Record vocals'] input[type=range]").fill("-12");
  await page.waitForTimeout(2500);
  const rp = await box(page, '[data-testid="record-panel"]');
  await marks(page, [
    { n: 1, sel: '[data-testid="record-steps"]', at: "tl" },
    { n: 2, sel: "aside[aria-label='Record vocals'] select", at: "tl" },
    { n: 3, sel: '[data-testid="input-meter"]', at: "l" },
    { n: 4, sel: "aside[aria-label='Record vocals'] input[type=range]", at: "tl" },
    { n: 5, sel: "aside[aria-label='Record vocals'] input[type=checkbox]", at: "l" },
    { n: 6, sel: "aside[aria-label='Record vocals'] select >> nth=1", at: "tl" },
    { n: 7, sel: '[data-testid="rec-start"]', at: "tl" },
  ]);
  await shot(page, "10-record-panel", { x: rp.x - 20, y: 60, width: rp.width + 20, height: 840 });
  await page.getByLabel("Count-in").selectOption("1");
  await page.getByTestId("rec-start").click();
  await expect(page.getByTestId("record-panel")).toHaveAttribute("data-state", "recording", { timeout: 10_000 });
  await page.waitForTimeout(2500);
  await shot(page, "11-recording");
  await page.getByTestId("rec-stop").click();
  await expect(page.getByTestId("takes").getByText("Take 1")).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(500);
  await shot(page, "12-take");
  await page.getByRole("button", { name: "Close", exact: true }).first().click();

  // 13-14. Export.
  await page.getByTestId("export").click();
  await page.waitForTimeout(300);
  let ex = await box(page, "dialog");
  await shot(page, "13-export", { x: ex.x - 10, y: ex.y - 10, width: ex.width + 20, height: ex.height + 20 });
  await page.getByTestId("export-go").click();
  await expect(page.getByTestId("export-files")).toBeVisible({ timeout: 15_000 });
  ex = await box(page, "dialog");
  await shot(page, "14-exported", { x: ex.x - 10, y: ex.y - 10, width: ex.width + 20, height: ex.height + 20 });
  await page.keyboard.press("Escape");

  // 15. A song without real stems.
  api = studioApi({ mockStems: true });
  const page2 = await page.context().newPage();
  await open(page2, api);
  await shot(page2, "15-no-stems", { x: 248, y: 0, width: 1352, height: 330 });
  await page2.close();

  // 16. Loading over a slow link.
  const page3 = await page.context().newPage();
  await page3.addInitScript(() => localStorage.setItem("omu.studio.hint.v1", "seen"));
  const slow = studioApi();
  await slow.install(page3);
  await page3.route("http://127.0.0.1:8999/files/**", async (route) => {
    if (route.request().url().includes(".preview.ogg")) await new Promise((r) => setTimeout(r, 4000));
    await route.fallback();
  });
  await page3.goto(`/songs/${SONG_ID}/studio`);
  await expect(page3.getByTestId("audio-loading")).toBeVisible({ timeout: 30_000 });
  await page3.waitForTimeout(1500);
  await page3.screenshot({ path: `${OUT}/16-loading.jpg`, type: "jpeg", quality: 85, clip: { x: 248, y: 0, width: 1352, height: 480 } });
  await page3.close();
});
