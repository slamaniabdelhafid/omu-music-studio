/**
 * JavaScript sent per route (D-127): loads each route of a production build (`next start`) in
 * Chromium and sums the JS responses (compressed bytes on the wire, and decoded size).
 *
 *   node scripts/bundle-size.mjs SONG_ID [--web http://localhost:3200]
 */
import { chromium } from "@playwright/test";

const args = process.argv.slice(2);
const song = args[0];
const i = args.indexOf("--web");
const WEB = i >= 0 ? args[i + 1] : "http://localhost:3200";
const routes = {
  library: "/library",
  create: "/create",
  song: `/songs/${song}`,
  studio: `/songs/${song}/studio`,
  edits: `/songs/${song}/studio/edits`,
};
const browser = await chromium.launch();
const out = {};
for (const [name, path] of Object.entries(routes)) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  const js = new Map();
  cdp.on("Network.responseReceived", (e) => {
    if (e.type === "Script")
      js.set(e.requestId, { url: e.response.url, wire: 0, decoded: 0 });
  });
  cdp.on("Network.dataReceived", (e) => {
    const r = js.get(e.requestId);
    if (r) r.decoded += e.dataLength;
  });
  cdp.on("Network.loadingFinished", (e) => {
    const r = js.get(e.requestId);
    if (r) r.wire = e.encodedDataLength;
  });
  await page.goto(`${WEB}${path}`, { waitUntil: "networkidle" });
  const all = [...js.values()];
  out[name] = {
    files: all.length,
    wire_kb: Math.round(all.reduce((a, r) => a + r.wire, 0) / 1024),
    decoded_kb: Math.round(all.reduce((a, r) => a + r.decoded, 0) / 1024),
  };
  await context.close();
}
await browser.close();
console.log(JSON.stringify(out, null, 2));
