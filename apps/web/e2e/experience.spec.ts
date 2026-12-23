import { expect, test, type Page } from "@playwright/test";
import { API, FakeApi, SONG_ID } from "./fake-api";

/** The Studio's first-time help, record flow, processing and export states (D-135). */

const SHOTS = "e2e/screenshots";

async function open(page: Page, api: FakeApi) {
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByTestId("audio-loading")).toHaveCount(0, { timeout: 30_000 });
}

test("first visit: a short how-it-works, dismissed for good; ? opens every shortcut", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  const hint = page.getByTestId("studio-hint");
  await expect(hint).toContainText("Space plays and pauses");
  await hint.getByRole("button", { name: "All shortcuts (?)" }).click();
  await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.getByTestId("studio").click({ position: { x: 600, y: 400 } });
  await page.keyboard.press("?");
  await expect(page.getByTestId("shortcuts")).toContainText("Split the selected clips");
  await page.screenshot({ path: `${SHOTS}/10-shortcuts.png` });
  await page.getByRole("button", { name: "Close" }).click();
  await hint.getByRole("button", { name: "Dismiss the tips" }).click();
  await expect(hint).toHaveCount(0);
  await page.reload();
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByTestId("studio-hint")).toHaveCount(0);
  // Every icon-only control in the toolbar has a name and a tooltip.
  const unnamed = await page.locator("header button").evaluateAll((els) => els.filter((b) => !b.textContent?.trim() && (!b.getAttribute("aria-label") || !b.getAttribute("title"))).length);
  expect(unnamed).toBe(0);
});

test("recording: steps, a red live state with a count-in, takes to compare, deleting asks first", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  await page.getByTestId("open-record").click();
  const panel = page.getByTestId("record-panel");
  await expect(panel.getByTestId("record-steps")).toContainText("Headphones on");
  await page.getByTestId("mic-on").click();
  await page.getByLabel("Count-in").selectOption("1");
  await page.getByTestId("rec-start").click();
  await expect(panel).toHaveAttribute("data-state", "counting");
  await expect(page.getByTestId("count-in")).toBeVisible();
  await expect(panel.getByRole("heading", { name: "Get ready…" })).toBeVisible();
  await expect(panel).toHaveAttribute("data-state", "recording", { timeout: 10_000 });
  await expect(panel.getByRole("heading", { name: "Recording" })).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/11-recording.png` });
  await page.waitForTimeout(1500);
  await page.getByTestId("rec-stop").click();
  await expect(page.getByTestId("takes").getByText("Take 1")).toBeVisible({ timeout: 15_000 });
  await expect(panel.getByTestId("record-steps").getByText("(done)")).toHaveCount(3);
  // Compare: solo the take.
  await panel.getByRole("button", { name: "Solo Take 1" }).click();
  await expect(panel.getByRole("button", { name: "Solo Take 1" })).toHaveAttribute("aria-pressed", "true");
  // Delete asks in a dialog; Cancel keeps it.
  await panel.getByRole("button", { name: "Delete Take 1" }).click();
  await expect(page.getByRole("dialog", { name: "Delete Take 1?" })).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByTestId("takes").getByText("Take 1")).toBeVisible();
  await panel.getByRole("button", { name: "Delete Take 1" }).click();
  await page.getByRole("button", { name: "Delete take", exact: true }).click();
  await expect(page.getByTestId("takes").getByText("Take 1")).toHaveCount(0);
  await page.keyboard.press("Control+z");
  await expect(page.getByTestId("takes").getByText("Take 1")).toBeVisible();
});

test("processing shows what it is and how long it has run; export shows progress, then the files", async ({ page }) => {
  const api = new FakeApi();
  await api.install(page);
  // Slow the jobs down so the progress states are on screen.
  await page.route(`${API}/v1/studio/*/jobs`, async (route) => {
    await new Promise((r) => setTimeout(r, 1500));
    await route.fallback();
  });
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("audio-loading")).toHaveCount(0, { timeout: 30_000 });
  await page.getByTestId("clip").first().click({ button: "right", position: { x: 40, y: 30 } });
  await page.getByTestId("context-menu").getByRole("menuitem", { name: "Edit…" }).click();
  await expect(page.getByTestId("process-ai_master")).toContainText("DSP");
  await expect(page.getByTestId("process-ai_mix")).toContainText("AI-assisted or DSP");
  await page.getByTestId("process-clean").click();
  await expect(page.getByTestId("process-progress")).toContainText("Clean vocals");
  await expect(page.getByTestId("versions").getByText("Clean vocals (DSP)")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("process-progress")).toHaveCount(0);

  await page.getByTestId("export").click();
  await page.getByRole("radio", { name: /MP3/ }).check();
  await page.getByTestId("export-go").click();
  await expect(page.getByTestId("export-dialog").getByRole("status")).toBeVisible();
  await expect(page.getByTestId("export-files")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("Ready. Your files:")).toBeVisible();
  expect(api.jobs.at(-1)).toMatchObject({ kind: "export", params: { format: "mp3" } });
  await page.screenshot({ path: `${SHOTS}/12-exported.png` });
});

test("a take stopped from the toolbar or with Space is kept; nothing else opens mid-take (review B-1)", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  await page.getByTestId("open-record").click();
  await page.getByTestId("mic-on").click();
  await page.getByLabel("Count-in").selectOption("0");
  await page.getByTestId("rec-start").click();
  await expect(page.getByTestId("record-timer")).toBeVisible();
  await page.waitForTimeout(1200);
  // Export can't take over the screen in the middle of a take.
  await page.getByTestId("export").click();
  await expect(page.getByTestId("export-dialog")).toHaveCount(0);
  await expect(page.getByTestId("record-panel")).toBeVisible();
  // A link inside the app can't leave mid-take either (final review B-1).
  await page.getByRole("link", { name: "Back to the song" }).click();
  await expect(page.getByText("Stop recording first.")).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/songs/${SONG_ID}/studio`));
  await expect(page.getByTestId("record-panel")).toBeVisible();
  // The toolbar's red button stops the take and keeps it.
  await page.getByRole("button", { name: "Stop recording" }).click();
  await expect(page.getByTestId("takes").getByText("Take 1")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("record-timer")).toHaveCount(0);
  expect(api.uploads).toHaveLength(1);
  // Space stops a second take the same way.
  await page.getByTestId("rec-start").click();
  await expect(page.getByTestId("record-timer")).toBeVisible();
  await page.waitForTimeout(1200);
  await page.getByTestId("record-panel").getByRole("heading", { name: "Recording" }).click();
  await page.keyboard.press("Space");
  await expect(page.getByTestId("takes").getByText("Take 2")).toBeVisible({ timeout: 15_000 });
  expect(api.uploads).toHaveLength(2);
});

test("Space and the toolbar's Stop at the same moment keep one take, not two (D-179)", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  await page.getByTestId("open-record").click();
  await page.getByTestId("mic-on").click();
  await page.getByLabel("Count-in").selectOption("0");
  await page.getByTestId("rec-start").click();
  await expect(page.getByTestId("record-timer")).toBeVisible();
  await page.waitForTimeout(600);
  await page.getByTestId("rec-stop").click();
  await expect(page.getByTestId("takes").getByText("Take 1")).toBeVisible({ timeout: 15_000 });
  // A second take. (A take stopped while the last stop's 1.5 s fallback fired was lost, the panel
  // left on "Saving…": a 20 ms window a browser test can't aim at; recorder.test.ts pins it.)
  await page.getByTestId("rec-start").click();
  await expect(page.getByTestId("record-timer")).toBeVisible();
  await page.waitForTimeout(300);
  await page.getByTestId("record-panel").getByRole("heading", { name: "Recording" }).click();
  // Space and the toolbar's stop in the same moment (before the page redraws): one take, not two.
  await page.evaluate(() => {
    document.body.dispatchEvent(new KeyboardEvent("keydown", { key: " ", bubbles: true }));
    (document.querySelector('button[aria-label="Stop recording"]') as HTMLButtonElement).click();
  });
  await expect(page.getByTestId("takes").getByText("Take 2")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("record-timer")).toHaveCount(0);
  await page.waitForTimeout(500);
  expect(api.uploads).toHaveLength(2);
  await expect(page.getByTestId("takes").getByText("Take 3")).toHaveCount(0);
});

test("keyboard only: move the playhead on the ruler, jump with Home/End, loop with L, add an effect from its menu", async ({ page }) => {
  const api = new FakeApi();
  await open(page, api);
  const position = async () => {
    const [m, s] = ((await page.getByTestId("position").textContent()) ?? "0:0").split(":");
    return Number(m) * 60 + Number(s);
  };
  await page.getByTestId("ruler").focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Shift+ArrowRight");
  await expect.poll(position).toBeGreaterThan(2); // a beat (0.5 s at 120 BPM) plus a bar (2 s)
  await expect(page.getByTestId("ruler")).toHaveAttribute("aria-valuetext", /00:0[2-3]/);
  await page.keyboard.press("End");
  await expect.poll(position).toBeGreaterThan(23);
  await page.keyboard.press("Home");
  await expect.poll(position).toBeLessThan(0.1);
  await page.getByTestId("studio").focus();
  await page.keyboard.press("l");
  await expect(page.getByTestId("loop")).toHaveAttribute("aria-pressed", "true");
  // Effects: the menu opens and closes from the keyboard; arrows never add one by accident.
  const add = page.getByRole("button", { name: "+ Add effect" });
  await add.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menu", { name: /Add an effect/ })).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("effects").locator(":scope > *")).toHaveCount(1);
  await expect(add).toBeFocused(); // focus came back
});
