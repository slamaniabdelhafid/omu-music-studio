/**
 * Report an error the web app caught (D-131): to the browser console, and to the API's log
 * (POST /v1/client-errors) so it sits next to the requests that led to it. Never throws, sends
 * the same message at most once every 10 seconds, and fails quietly when the API can't be reached
 * (or, in the SaaS phase, when the call isn't signed in: the console still has it).
 */
import { API_URL } from "@/lib/api/client";

const sent = new Map<string, number>();

export type ErrorKind = "render" | "uncaught" | "rejection";

export function reportError(error: unknown, kind: ErrorKind = "render", digest?: string): void {
  try {
    const err = error instanceof Error ? error : new Error(typeof error === "string" ? error : "unknown error");
    console.error(`[omu] ${kind}:`, err);
    const key = `${kind}:${err.message}`;
    const now = Date.now();
    if ((sent.get(key) ?? 0) > now - 10_000) return;
    sent.set(key, now);
    const body = JSON.stringify({
      message: err.message.slice(0, 2000) || err.name,
      kind,
      where: typeof location === "undefined" ? "" : location.pathname.slice(0, 300),
      stack: (err.stack ?? "").slice(0, 4000),
      digest: digest?.slice(0, 100) ?? null,
    });
    void fetch(`${API_URL}/v1/client-errors`, { method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: true }).catch(() => {});
  } catch {
    /* reporting must never cause a second error */
  }
}
