import { expect, test, type Page } from "@playwright/test";
import { API, FakeApi, SONG_ID } from "./fake-api";

/**
 * The black "This page couldn't load" page (D-131). Its cause: edits that read the input event
 * (`e.currentTarget.checked`/`.value`) inside the document update, which runs after React has
 * cleared the event's currentTarget, so the update threw during render. Clicking Snap was enough.
 * Also: any crash now shows a readable error with Try again, and is reported to the API.
 */

async function open(page: Page, api: FakeApi) {
  await api.install(page);
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByTestId("audio-loading")).toHaveCount(0, { timeout: 30_000 });
}

test("Snap, the grid, the recording offset and every clip slider change without breaking the page", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const api = new FakeApi();
  await open(page, api);
  const snap = page.getByRole("checkbox", { name: "Snap" });
  await snap.click();
  await expect(snap).not.toBeChecked();
  await snap.click();
  await expect(snap).toBeChecked();
  await page.getByRole("combobox", { name: "Grid" }).selectOption("1/8");
  await page.getByRole("button", { name: "Settings" }).click();
  await page.locator("#latency").fill("40");
  await expect(page.getByText("Recording offset: 40 ms")).toBeVisible();

  // The clip panel: every slider, and a rename on blur.
  await page.getByTestId("clip").first().click({ button: "right" });
  await page.getByRole("menuitem", { name: "Edit…" }).click();
  const panel = page.getByTestId("clip-panel");
  for (const name of ["Clip volume", "Fade in", "Fade out"]) await panel.getByRole("slider", { name }).fill("1");
  await panel.getByRole("textbox", { name: "Clip name" }).fill("Lead");
  await panel.getByRole("textbox", { name: "Clip name" }).press("Enter");
  await expect(page.getByTestId("clip").first()).toContainText("Lead");

  // The mixer's faders.
  await page.getByRole("slider", { name: /Master volume|Master/ }).first().fill("-3");
  await expect(page.getByTestId("studio")).toBeVisible();
  await expect(page.getByText("This page couldn’t load")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("a crash shows what happened, Try again, and is reported to the API", async ({ page }) => {
  const api = new FakeApi();
  const reports: unknown[] = [];
  await api.install(page);
  // A project the Studio can't draw (no tracks list): the page must not go blank.
  await page.route(`${API}/v1/songs/${SONG_ID}/studio`, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", headers: { "access-control-allow-origin": "*" }, body: JSON.stringify({ ...api.project(), data: { ...api.doc, tracks: "broken" } }) }),
  );
  await page.route(`${API}/v1/client-errors`, async (route) => {
    if (route.request().method() === "POST") reports.push(route.request().postDataJSON());
    await route.fulfill({ status: 204, headers: { "access-control-allow-origin": "*" } });
  });
  await page.goto(`/songs/${SONG_ID}/studio`);
  await expect(page.getByRole("heading", { name: "The Studio stopped" })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to the song" })).toHaveAttribute("href", `/songs/${SONG_ID}`);
  await expect.poll(() => reports.length).toBeGreaterThan(0);
  expect(reports[0]).toMatchObject({ kind: "render", where: `/songs/${SONG_ID}/studio` });
});
