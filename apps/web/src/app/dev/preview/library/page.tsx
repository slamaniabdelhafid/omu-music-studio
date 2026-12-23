"use client";

/**
 * Development-only design preview of the library screen with SAMPLE data (no account, no API).
 * Used for visual QA and the impeccable audit/critique. 404s in production (see ../../layout.tsx).
 * States: ?state=running|ready|failed|empty|loading|error
 */
import { useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState, useSyncExternalStore } from "react";
import { SongCard } from "@/components/library/song-card";
import { SongList } from "@/components/library/song-list";
import { AppRailView } from "@/components/shell/app-rail";
import type { Schemas } from "@/lib/api/client";

type Kind = "running" | "ready" | "failed";
const minutesAgo = (m: number) => new Date(Date.now() - m * 60_000).toISOString();
const STAGES = ["direction", "reference_analysis", "sample_analysis", "blueprint", "generation", "critic", "selection", "mixing", "mastering"] as const;
const COSTS: Schemas["CostsOut"] = { full_generation: 5, cheap_regeneration: 1, voice_training: 50 };

function stagesFor(kind: Kind): Schemas["StageStateOut"][] {
  const upTo = { running: 5, ready: 9, failed: 4 }[kind];
  return STAGES.slice(0, kind === "failed" ? upTo + 1 : upTo).map((stage, i) => ({
    stage,
    status: kind === "failed" && i === upTo ? "failed" : stage.endsWith("analysis") ? "skipped" : "succeeded",
  }));
}

function run(kind: Kind): Schemas["RunSummaryOut"] {
  return {
    id: `run-${kind}`,
    status: ({ running: "running", ready: "succeeded", failed: "failed" } as const)[kind],
    current_stage: kind === "running" ? "critic" : null,
    stages: stagesFor(kind),
  };
}

function songs(kind: Kind, wav: string): Schemas["SongSummaryOut"][] {
  const ready = (id: string, title: string, mins: number, versions: number, secs: number): Schemas["SongSummaryOut"] => ({
    id, title, status: "ready", project_id: null, current_version_id: `${id}-v${versions}`, updated_at: minutesAgo(mins),
    version_count: versions, current_version_number: versions, duration_s: secs, master_url: wav || null, latest_run: run("ready"),
  });
  const first: Schemas["SongSummaryOut"] = {
    id: "s1", title: "Neon on the Wet Road",
    status: ({ running: "generating", ready: "ready", failed: "failed" } as const)[kind],
    project_id: null, current_version_id: "s1-v2", updated_at: minutesAgo(2),
    version_count: 2, current_version_number: 2, duration_s: 168, master_url: wav || null, latest_run: run(kind),
  };
  return [
    first,
    ready("s2", "Kitchen Light at 3 A.M.", 95, 5, 201),
    ready("s3", "Holding On (demo for Mara)", 60 * 26, 1, 143),
    { id: "s4", title: "Low Tide Waltz", status: "failed", project_id: null, current_version_id: null, updated_at: minutesAgo(60 * 24 * 4),
      version_count: 0, current_version_number: null, duration_s: null, master_url: null, latest_run: run("failed") },
    ready("s5", "Second-Hand Summer", 60 * 24 * 12, 3, 187),
  ];
}

function detail(summary: Schemas["SongSummaryOut"], wav: string): Schemas["SongOut"] {
  const versions = Array.from({ length: summary.version_count }, (_, i) => ({
    id: `${summary.id}-v${i + 1}`, version_number: i + 1, generation_id: `g${i}`, selected_candidate_id: null,
    mix_url: null, master_url: wav || null, duration_s: summary.duration_s, created_at: minutesAgo(60 * (summary.version_count - i)),
  }));
  return { ...summary, messages: [], versions, latest_generation_id: summary.latest_run?.id ?? null };
}

function generation(summary: Schemas["SongSummaryOut"]): Schemas["GenerationDetailOut"] | undefined {
  const r = summary.latest_run;
  if (!r) return undefined;
  return {
    id: r.id, song_id: summary.id, kind: "create", status: r.status, entry_stage: "direction", current_stage: r.current_stage,
    parent_generation_id: null, credits_reserved: 5, error_code: null, created_at: minutesAgo(3), finished_at: null,
    candidates: [], stages: r.stages.map((s) => ({ ...s, output: {}, duration_ms: 1200, input_tokens: null, output_tokens: null })),
  };
}

const noop = () => () => {};

function useSampleWav(): string {
  // A short synthesized tone so the player has something real to play (sample only). Blob URLs
  // exist only in the browser, so it's built only on the client (no hydration mismatch).
  const onClient = useSyncExternalStore(noop, () => true, () => false);
  return useMemo(() => (onClient ? synthWavUrl() : ""), [onClient]);
}

function synthWavUrl(): string {
  const rate = 22050, seconds = 6, n = rate * seconds;
  const buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const w = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const t = i / rate, env = 0.4 + 0.6 * Math.exp(-8 * (t % 0.5));
    const s = (Math.sin(2 * Math.PI * 220 * t) + Math.sin(2 * Math.PI * 277 * t) + Math.sin(2 * Math.PI * 330 * t)) / 3;
    v.setInt16(44 + i * 2, s * env * 0.5 * 32767, true);
  }
  return URL.createObjectURL(new Blob([buf], { type: "audio/wav" }));
}

function Preview() {
  const state = useSearchParams().get("state") ?? "running";
  const kind: Kind = state === "ready" ? "ready" : state === "failed" ? "failed" : "running";
  const [selected, setSelected] = useState("s1");
  const wav = useSampleWav();

  const all = songs(kind, wav);
  const list = state === "empty" ? [] : state === "loading" || state === "error" ? undefined : all;
  const summary = all.find((s) => s.id === selected) ?? all[0];
  const empty = list?.length === 0;

  return (
    <div className="flex h-dvh overflow-hidden">
      <AppRailView pathname="/library" me={{ credits: 142, plan: "pro" }} showAccount={false} />
      <main className="min-w-0 flex-1 overflow-y-auto max-sm:pb-16">
        <p className="bg-n6 px-8 py-1.5 text-xs text-n2">Design preview with sample data. Not real songs.</p>
        <div className={empty ? "min-h-full" : "grid min-h-full grid-cols-1 xl:grid-cols-[minmax(520px,1fr)_minmax(400px,480px)]"}>
          <SongList
            songs={list}
            selectedId={selected}
            onSelect={setSelected}
            loading={state === "loading"}
            error={state === "error"}
            onRetry={() => {}}
            cost={5}
          />
          {!empty && (
            <aside aria-label="Selected song" className="border-t border-n7 px-4 py-9 sm:px-8 xl:border-t-0 xl:border-l">
              {list && (
                <SongCard key={summary.id} song={detail(summary, wav)} generation={generation(summary)} costs={COSTS} onRetry={() => {}} />
              )}
            </aside>
          )}
        </div>
      </main>
    </div>
  );
}

export default function LibraryPreviewPage() {
  return (
    <Suspense>
      <Preview />
    </Suspense>
  );
}
