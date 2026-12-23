"use client";

/**
 * Development-only design preview of the Studio with SAMPLE data (no account, no API).
 * Used for visual QA and the headless check. 404s in production (see ../../layout.tsx).
 * States: ?state=ready|edited|busy|empty|gpu-stopped
 */
import { useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState, useSyncExternalStore } from "react";
import { AppRailView } from "@/components/shell/app-rail";
import type { Exchange } from "@/components/studio/chat-dock";
import { StudioView } from "@/components/studio/studio-view";
import type { Schemas } from "@/lib/api/client";

const NOW = "2026-10-21T10:00:00Z";
const SECTIONS: Schemas["SectionOut"][] = [
  { name: "Intro", kind: "intro", duration_s: 8, energy: 0.25 },
  { name: "Verse", kind: "verse", duration_s: 16, energy: 0.45 },
  { name: "Chorus", kind: "chorus", duration_s: 16, energy: 0.9 },
  { name: "Verse 2", kind: "verse", duration_s: 16, energy: 0.5 },
  { name: "Chorus", kind: "chorus", duration_s: 16, energy: 0.95 },
  { name: "Outro", kind: "outro", duration_s: 8, energy: 0.2 },
];

function sampleSong(state: string, wav: string): Schemas["SongOut"] {
  const empty = state === "empty";
  return {
    id: "s1", title: "Neon on the Wet Road", status: state === "busy" || empty ? "generating" : "ready", project_id: null,
    current_version_id: empty ? null : "v1", updated_at: NOW, version_count: empty ? 0 : 1, current_version_number: empty ? null : 1,
    duration_s: 80, master_url: wav || null, latest_run: null, latest_generation_id: null,
    versions: empty
      ? []
      : [{ id: "v1", version_number: 1, generation_id: "g1", selected_candidate_id: null, kind: "create", entry_stage: "direction", mix_url: null, master_url: wav || null, duration_s: 80, created_at: NOW }],
    messages: [
      { id: "m1", seq: 1, role: "user", content: "A late-night drive through a city after rain. Synth-pop, melancholic but moving.", generation_id: "g1", created_at: NOW },
      ...(empty ? [] : [{ id: "m2", seq: 2, role: "assistant" as const, content: "Version 1 is ready: synth-pop, 104 bpm in F minor.", generation_id: "g1", created_at: NOW }]),
    ],
  };
}

function sampleVersion(): Schemas["VersionDetailOut"] {
  return {
    id: "v1", version_number: 1, kind: "create", entry_stage: "direction", created_at: NOW, takes: [], selected_index: null,
    selection_reason: null, ranking: [], brief: null, mix: null, master: null,
    plan: { bpm: 104, key: "F minor", time_signature: "4/4", sections: SECTIONS, notes: "" },
  };
}

const settings = (p: Partial<Schemas["TrackSettings"]> = {}): Schemas["TrackSettings"] => ({
  gain_db: 0, pan: 0, muted: false, soloed: false, pitch_semitones: 0, stretch_ratio: 1, chain: [], automation: [], sample: {}, ...p,
});

const REVERB = { op: "add_effect", track: "mix", effect: "reverb", mix: 0.3, size: 0.6, range: { start_s: 40, end_s: 56 } };
const LOUDER = { op: "set_gain", track: "mix", db: 2, range: null };

function sampleEdits(edited: boolean, undone = false): Schemas["EditsOut"] {
  const batches = edited ? [{ id: "b1", message_id: "m3", ops: [REVERB, LOUDER], undone }] : [];
  const active = edited && !undone;
  return {
    version_id: "v1", version_number: 1, carries_over_to_new_versions: false, scope_note: "These edits belong to version 1. A new version starts with no edits; these stay on this one.", schema_version: 1, batches,
    effective: { mix: settings(active ? { gain_db: 2, chain: [REVERB] } : {}) },
    can_undo: active, can_redo: edited && undone,
  };
}

function reply(kind: string, text: string, edits: Schemas["EditsOut"]): Schemas["ChatOut"] {
  const n = Math.random().toString(36).slice(2);
  const creative = kind === "creative_edit";
  return {
    kind, reply: text, applied: kind === "mix_edit" ? [REVERB, LOUDER] : [], clamped: kind === "mix_edit" ? ["op 2 (set_gain): db 20 is outside -24..12, used 12"] : [],
    rejected: [], question: kind === "clarify" ? text : null,
    regeneration: creative ? { entry_stage: "generation", rationale: "New drums need new takes.", needs_gpu: true, edits_carry_over: false, edits_left_behind: 0 } : null,
    user_message_id: `u-${n}`, reply_message_id: `r-${n}`, edits,
  };
}

const noop = () => () => {};
function useSampleWav(): string {
  const onClient = useSyncExternalStore(noop, () => true, () => false);
  return useMemo(() => (onClient ? synthWavUrl() : ""), [onClient]);
}

function synthWavUrl(): string {
  const rate = 8000, seconds = 80, n = rate * seconds;
  const buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const w = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const t = i / rate, env = 0.4 + 0.6 * Math.exp(-8 * (t % 0.5));
    v.setInt16(44 + i * 2, Math.round(Math.sin(2 * Math.PI * 174.6 * t) * env * 0.3 * 32767), true);
  }
  return URL.createObjectURL(new Blob([buf], { type: "audio/wav" }));
}

function Preview() {
  const state = useSearchParams().get("state") ?? "ready";
  const wav = useSampleWav();
  const [edits, setEdits] = useState(() => sampleEdits(state === "edited"));
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [snaps, setSnaps] = useState<Schemas["SnapshotOut"][]>([{ id: "snap-1", name: "first mix", ops: 2 }]);
  return (
    <div className="flex h-dvh overflow-hidden">
      <AppRailView pathname="/library" me={{ credits: 0, plan: "free" }} showAccount={false} />
      <main className="min-w-0 flex-1 overflow-y-auto max-sm:pb-16">
        <StudioView
          song={sampleSong(state, wav)}
          version={state === "empty" ? undefined : sampleVersion()}
          edits={state === "empty" ? undefined : edits}
          busy={state === "busy"}
          exchanges={exchanges}
          onSend={async (text) => {
            await new Promise((r) => setTimeout(r, 300));
            const lower = text.toLowerCase();
            const kind = /better|improve/.test(lower) ? "clarify" : /drums|mood|genre/.test(lower) ? "creative_edit" : "mix_edit";
            const next = kind === "mix_edit" ? sampleEdits(true) : edits;
            const words = {
              mix_edit: "More reverb on the second chorus and the mix a little louder. 2 mix changes applied.",
              creative_edit: "New drums need new audio. The new-audio part would re-run from generation. Nothing starts until you confirm.",
              clarify: "Do you mean a louder, more polished master, or a different take?",
            }[kind];
            const result = reply(kind, words, next);
            setEdits(next);
            setExchanges((xs) => [...xs, { text, result }]);
            return result;
          }}
          onConfirm={async () => new Promise((r) => setTimeout(r, 300))}
          confirmBlockedBecause={state === "gpu-stopped" ? "The rented GPU is stopped, so new audio can’t be made right now." : null}
          onUndo={() => setEdits(sampleEdits(true, true))}
          onRedo={() => setEdits(sampleEdits(true))}
          stepPending={false}
          snapshots={{
            snapshots: snaps,
            onTake: async (name) => {
              await new Promise((r) => setTimeout(r, 200));
              setSnaps((xs) => [...xs, { id: `snap-${xs.length + 1}`, name, ops: edits.batches.filter((b) => !b.undone).flatMap((b) => b.ops).length }]);
            },
            onRestore: async () => {
              await new Promise((r) => setTimeout(r, 200));
              setSnaps((xs) => [...xs, { id: `snap-${xs.length + 1}`, name: "before restoring", ops: 0 }]);
            },
          }}
        />
      </main>
    </div>
  );
}

export default function StudioPreviewPage() {
  return (
    <Suspense>
      <Preview />
    </Suspense>
  );
}
