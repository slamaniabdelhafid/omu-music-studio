import { expect, test, type Route } from "@playwright/test";
import { API } from "./fake-api";

/**
 * The New song journey (Phase 6): describe a song, pick the lyrics' language and the number of
 * takes, send it; the request carries what was chosen and the Library opens on the new song.
 * The API is faked at the network layer (no database, worker or GPU); the pipeline itself is
 * covered by the API's integration tests.
 */

const SONG = "33333333-3333-4333-8333-333333333333";
const NOW = "2026-11-15T10:00:00Z";

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body), headers: { "access-control-allow-origin": "*" } });
}

test("New song: the form sends the brief, language and takes; the Library opens on it", async ({ page }) => {
  const created: Record<string, unknown>[] = [];
  let songs: unknown[] = [];
  await page.route(`${API}/**`, (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (req.method() === "OPTIONS") return route.fulfill({ status: 204, headers: { "access-control-allow-origin": "*", "access-control-allow-methods": "*", "access-control-allow-headers": "*" } });
    if (path === "/v1/me")
      return json(route, { user_id: SONG, workspace_id: SONG, plan: "free", credits: 0, costs: { full_generation: 0, cheap_regeneration: 0, voice_training: 0 }, takes_per_song: 3, personal_mode: true, auth_mode: "local" });
    if (path === "/v1/gpu") return json(route, { status: "not_configured", spend_usd: 0, cap_usd: 20, ask_at_usd: 15, unpriced_pods: 0, idle_stop_minutes: 30, terminates: false });
    if (path === "/v1/songs" && req.method() === "POST") {
      created.push(req.postDataJSON());
      songs = [{ id: SONG, title: "Mar de Prata", status: "generating", project_id: null, current_version_id: null, updated_at: NOW, version_count: 0, current_version_number: null, duration_s: null, master_url: null, latest_run: null, latest_generation_id: null }];
      return json(route, { song_id: SONG, generation: { id: SONG, song_id: SONG, kind: "create", status: "queued" } }, 201);
    }
    if (path === "/v1/songs") return json(route, songs);
    return json(route, { detail: `not faked: ${req.method()} ${path}` }, 404);
  });

  await page.goto("/create");
  await page.getByLabel("What’s the song about?").fill("Brazilian phonk, 130 BPM, distorted 808s, a chopped vocal hook");
  await page.getByLabel(/^Lyrics/).fill("Mar de prata, luz do dia");
  await page.getByLabel("Language of the lyrics").selectOption("pt");
  await page.getByLabel("Takes").selectOption("2");
  await page.getByRole("button", { name: /Send to the crew/ }).click();

  await expect.poll(() => created.length).toBe(1);
  const input = (created[0] as { input: Record<string, unknown> }).input;
  expect(input).toMatchObject({ language: "pt", takes: 2 });
  expect(String(input.prompt)).toContain("Brazilian phonk");
  await expect(page).toHaveURL(new RegExp(`/library\\?song=${SONG}`));
  await page.screenshot({ path: "e2e/screenshots/20-created.png" });
});
