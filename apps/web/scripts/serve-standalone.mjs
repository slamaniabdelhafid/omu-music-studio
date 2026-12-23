// Start the production build the way Next documents for `output: "standalone"` (D-072):
// `node .next/standalone/server.js`, with the static files and public/ copied beside it.
// `next start` warns that it doesn't work with standalone output, so `npm run start` and the
// server's omu-web unit both come here.
//
// The bind address is OMU_WEB_HOST (default localhost), not HOSTNAME, which shells often set
// to the machine's name. PORT defaults to 3000.
import { cpSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const standalone = join(web, ".next", "standalone");
const server = join(standalone, "server.js");

if (!existsSync(server)) {
  console.error(`No standalone build at ${server}: run \`npm run build\` first.`);
  process.exit(1);
}
// Next leaves these out of the standalone folder on purpose; the server needs them beside it.
cpSync(join(web, ".next", "static"), join(standalone, ".next", "static"), { recursive: true });
if (existsSync(join(web, "public"))) {
  cpSync(join(web, "public"), join(standalone, "public"), { recursive: true });
}

process.env.HOSTNAME = process.env.OMU_WEB_HOST || "localhost";
process.env.PORT ||= "3000";
process.env.NODE_ENV = "production";
await import(pathToFileURL(server).href);
