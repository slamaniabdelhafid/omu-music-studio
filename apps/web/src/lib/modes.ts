// Personal-use phase switches, inlined from next.config.ts (same env and defaults as the API).
// PERSONAL_MODE: no credits, prices or billing anywhere (D-040).
// AUTH_MODE=local: no login, no Clerk at all; the API serves one built-in owner (D-041).

export const PERSONAL_MODE = process.env.OMU_PERSONAL_MODE === "true";
export const LOCAL_AUTH = process.env.OMU_AUTH_MODE === "local";
export const AUTH_MODE: "clerk" | "local" = LOCAL_AUTH ? "local" : "clerk";

// The landing page's email-capture CTA (no backend, D-046). Off unless explicitly "true".
export const LANDING_WAITLIST = process.env.NEXT_PUBLIC_LANDING_WAITLIST === "true";
