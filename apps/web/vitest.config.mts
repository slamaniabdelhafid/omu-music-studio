import path from "node:path";
import { defineConfig } from "vitest/config";

// Component and route tests (D-081): jsdom, Testing Library, the app's "@/" alias.
export default defineConfig({
  // "cn" (exactly: not "cn/config") is OMU's configured merger (src/lib/cn.ts, D-134).
  resolve: {
    alias: [
      { find: /^cn$/, replacement: path.resolve(import.meta.dirname, "src/lib/cn.ts") },
      { find: "@", replacement: path.resolve(import.meta.dirname, "src") },
    ],
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./vitest.setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
