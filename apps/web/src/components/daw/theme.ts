import type { TrackKind } from "@/lib/daw/model";

/** Studio colours (D-118): orange/red for vocals and recording, teal for instrumental tracks. */
export const KIND_COLOR: Record<TrackKind, { main: string; soft: string; wave: string }> = {
  vocal: { main: "#ff6b3d", soft: "rgba(255,107,61,0.26)", wave: "#ff8a5c" },
  ai_vocal: { main: "#f59e5b", soft: "rgba(245,158,91,0.22)", wave: "#f7b27a" },
  instrumental: { main: "#2cc9b8", soft: "rgba(44,201,184,0.22)", wave: "#4fd9c9" },
  mix: { main: "#8ea0bf", soft: "rgba(142,160,191,0.14)", wave: "#a9b7d1" },
  other: { main: "#a78bfa", soft: "rgba(167,139,250,0.16)", wave: "#bba5fb" },
};

export const KIND_LABEL: Record<TrackKind, string> = {
  vocal: "Vocal",
  ai_vocal: "AI vocal",
  instrumental: "Instrumental",
  mix: "Full mix",
  other: "Audio",
};

export const REC = "#ff3b3b";
export const TRACK_H = 84;
export const RULER_H = 32;
export const HEADER_W = 264;
/** Track headers on phones (D-184): name, mute and solo; volume and pan stay in the mixer. */
export const HEADER_W_COMPACT = 128;
/** Below this width the transport moves into a bottom dock (D-184). */
export const DOCK_BELOW = 1100;

export function clock(t: number, ms = true): string {
  const s = Math.max(0, t);
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  const milli = Math.floor((s % 1) * 1000);
  return `${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}${ms ? `.${String(milli).padStart(3, "0")}` : ""}`;
}
