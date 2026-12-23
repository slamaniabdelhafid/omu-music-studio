import type { Schemas } from "@/lib/api/client";

/**
 * What the guard will do next, in one line (D-115, 5d), so a stop is never a surprise: while a
 * song holds the GPU it stays on; otherwise it stops (or terminates) after the idle time, which
 * is longer until this session's first song has succeeded (the setup grace); the session cap
 * applies either way, whichever comes first.
 */
export function gpuIdleNote(gpu: Schemas["GpuStatusOut"]): string | null {
  if (gpu.status !== "running" || gpu.song_holds == null) return null;
  const verb = gpu.terminates ? "Terminates" : "Stops";
  const cap = gpu.session_cap_in_s ?? null;
  if (gpu.song_holds) {
    const what = gpu.song_running ? "running" : "queued";
    const note = gpu.setup_grace
      ? `The first song is ${what}; after it finishes, the idle clock starts.`
      : `A song is ${what}: the GPU stays on (unless spend reaches the cap or the session limit).`;
    // The session cap still applies; a running song may finish for up to 15 more minutes.
    return cap != null && cap <= 30 * 60 ? `${note} The session cap comes ${due(cap)}.` : note;
  }
  const idle = gpu.idle_stop_in_s ?? 0;
  if (cap != null && cap < idle) return `${verb} ${due(cap)}: the session cap.`;
  const setup = gpu.setup_grace ? " (setup time: the first song hasn’t run yet)" : "";
  return `${verb} ${due(idle)} unless a song is queued${setup}.`;
}

function due(seconds: number): string {
  const minutes = Math.ceil(seconds / 60);
  return minutes <= 0 ? "at the next check" : `in ${minutes} min`;
}

/**
 * Stopped pods OMU can't price are not in the spend total, and `session start` refuses until they
 * are settled (UX review 2026-12-10): say so next to the total instead of showing room that isn't there.
 */
export function unpricedNote(count: number | undefined): string | null {
  if (!count || count <= 0) return null; // an older API sends no count
  const pods = count === 1 ? "1 stopped pod isn’t" : `${count} stopped pods aren’t`;
  return `${pods} priced yet, so it’s not in this total and a new session is refused until it’s settled (gpu.py reconcile).`;
}
