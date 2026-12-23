import type { NextConfig } from "next";

// Env: package.json scripts start Next through `dotenv -e ../../.env`, so the
// monorepo's single root .env reaches every Next process (proxy included). Only NEXT_PUBLIC_*
// values are exposed to the browser.

// Personal-use phase switches (D-040, D-041), read from the same PERSONAL_MODE / AUTH_MODE the
// API reads, with the API's defaults: personal mode on unless "false"; auth "local" while
// personal, else "clerk". Inlined when Next starts or builds, so restart after changing them.
const personalMode = process.env.PERSONAL_MODE?.trim().toLowerCase() !== "false";
const authMode = process.env.AUTH_MODE?.trim() || (personalMode ? "local" : "clerk");

const nextConfig: NextConfig = {
  output: "standalone", // self-contained server bundle for the Docker image
  // Dev only (D-184): the "N" badge sat over the Studio's first mixer strip once the Studio lost
  // its rail. Compile and runtime errors still show.
  devIndicators: false,
  env: {
    OMU_PERSONAL_MODE: String(personalMode),
    OMU_AUTH_MODE: authMode,
  },
};

export default nextConfig;
