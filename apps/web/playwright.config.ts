import { defineConfig } from "@playwright/test";

/**
 * Browser tests of the Studio (D-118). The web app runs for real (next dev); the API is answered
 * by a small in-memory fake at the network layer (e2e/fake-api.ts), so the tests need no
 * database, worker or GPU and are deterministic. The real API is covered by the pytest
 * integration tests (apps/api/tests/integration/test_studio.py). Chromium's fake microphone
 * supplies the recording input.
 */
export default defineConfig({
  testDir: "e2e",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  workers: 1,
  forbidOnly: !!process.env.CI,
  reporter: [["list"]],
  outputDir: "e2e/.results",
  // Loads the first pages once before any test, and prints how long each took (D-190).
  globalSetup: "./e2e/warm-up.ts",
  use: {
    baseURL: "http://localhost:3100",
    viewport: { width: 1600, height: 960 },
    permissions: ["microphone"],
    launchOptions: {
      args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--enable-precise-memory-info"],
    },
  },
  webServer: {
    command: "npx next dev -H localhost -p 3100",
    url: "http://localhost:3100/library",
    reuseExistingServer: true,
    timeout: 240_000,
    env: { NEXT_PUBLIC_API_URL: "http://127.0.0.1:8999", PERSONAL_MODE: "true", AUTH_MODE: "local" },
  },
});
