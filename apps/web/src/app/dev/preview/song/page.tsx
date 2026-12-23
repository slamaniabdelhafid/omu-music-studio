"use client";

/**
 * Development-only design preview of the song screen with SAMPLE data (no account, no API).
 * Used for visual QA and the impeccable audit/critique. 404s in production (see ../../layout.tsx).
 * States: ?state=ready|running|failed|first|short|error|voice (converted to the owner's voice)|voicefailed
 *   (asked for the voice, kept the AI vocal)  (&v=<n> picks a version)
 */
import { useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState, useSyncExternalStore } from "react";
import { AppRailView } from "@/components/shell/app-rail";
import { SongView } from "@/components/song/song-view";
import type { Schemas } from "@/lib/api/client";

const minutesAgo = (m: number) => new Date(Date.now() - m * 60_000).toISOString();
const STAGES = ["direction", "reference_analysis", "sample_analysis", "blueprint", "generation", "critic", "selection", "mixing", "mastering"] as const;
const COSTS: Schemas["CostsOut"] = { full_generation: 5, cheap_regeneration: 1, voice_training: 50 };
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const PROMPT =
  "A late-night drive through a city after rain. Synth-pop, a bit melancholic but it keeps moving forward. Think the Chromatics or early M83. Female vocal, close and breathy. The chorus should feel like the moment the lights turn green and you finally let go.";

function song(state: string, wav: string): Schemas["SongOut"] {
  const n = state === "first" ? 0 : 3;
  const versions: Schemas["VersionOut"][] = [
    { kind: "create", entry_stage: "direction", at: 60 * 26 },
    { kind: "regenerate", entry_stage: "blueprint", at: 60 * 3 },
    { kind: "regenerate", entry_stage: "selection", at: 40 },
  ]
    .slice(0, n)
    .map((v, i) => ({
      id: `v${i + 1}`, version_number: i + 1, generation_id: `g${i + 1}`, selected_candidate_id: null,
      kind: v.kind as "create" | "regenerate", entry_stage: v.entry_stage as Schemas["Stage"],
      mix_url: null, master_url: wav || null, duration_s: [184, 196, 196][i], created_at: minutesAgo(v.at),
    }));
  const msg = (id: string, role: "user" | "assistant", content: string, at: number, g: string): Schemas["MessageOut"] => ({
    id, seq: Number(id.slice(1)), role, content, generation_id: g, created_at: minutesAgo(at),
  });
  const messages = [
    msg("m1", "user", PROMPT, 60 * 26 + 2, "g1"),
    ...(n
      ? [
          msg("m2", "assistant", "Version 1 is ready: synth-pop, 104 bpm in F minor. The critic picked take 2 of 3.", 60 * 26 - 1, "g1"),
          msg("m3", "user", "Make the chorus bigger, and let the last chorus run longer.", 60 * 3 + 2, "g2"),
          msg("m4", "assistant", "A bigger, longer final chorus changes the song's structure, so the arrangement is re-planned.", 60 * 3 + 1, "g2"),
          msg("m5", "assistant", "Version 2 is ready: synth-pop, 104 bpm in F minor. The critic picked take 1 of 3.", 60 * 3 - 1, "g2"),
          msg("m6", "assistant", "Switching to take 3.", 41, "g3"),
          msg("m7", "assistant", "Version 3 is ready: synth-pop, 104 bpm in F minor. Using take 3, as you asked.", 40 - 1, "g3"),
        ]
      : []),
    ...(state === "running" ? [msg("m8", "user", "Warmer vocal, a little less reverb on it.", 1, "g4"), msg("m9", "assistant", "That's a mix change, so the mixer takes it from here.", 1, "g4")] : []),
  ];
  return {
    id: "s1", title: "Neon on the Wet Road",
    status: state === "running" || state === "first" ? "generating" : "ready",
    project_id: null, current_version_id: n ? `v${n}` : null, updated_at: minutesAgo(1),
    version_count: n, current_version_number: n || null, duration_s: 196, master_url: wav || null, latest_run: null,
    messages, versions, latest_generation_id: "g-latest",
  };
}

function generation(state: string): Schemas["GenerationDetailOut"] | undefined {
  if (state !== "running" && state !== "failed" && state !== "first") return undefined;
  const upTo = state === "running" ? 7 : state === "first" ? 4 : 5;
  const stages = STAGES.slice(0, state === "failed" ? upTo + 1 : upTo).map((stage, i) => ({
    stage,
    status: (state === "failed" && i === upTo ? "failed" : state === "running" && i < 7 ? "inherited" : stage.endsWith("analysis") ? "skipped" : "succeeded") as Schemas["StageStatus"],
    output: {}, duration_ms: 1200, input_tokens: null, output_tokens: null,
  }));
  return {
    id: "g-latest", song_id: "s1", kind: state === "first" ? "create" : "regenerate",
    status: state === "failed" ? "failed" : "running", entry_stage: state === "running" ? "mixing" : state === "failed" ? "blueprint" : "direction",
    current_stage: state === "failed" ? null : (STAGES[upTo] as Schemas["Stage"]),
    parent_generation_id: null, credits_reserved: 1, error_code: null, created_at: minutesAgo(1), finished_at: null, stages, candidates: [],
  };
}

const CRITIQUES = [
  "Holds the mood all the way through and the chorus lifts the way you described. The vocal sits a little far back in the second verse.",
  "Closest to your references, with a strong hook, but the bridge loses the forward motion you asked for.",
  "Good energy, but it leans brighter and more upbeat than the brief. The vocal is the most intimate of the three.",
];

function versionDetail(id: string, wav: string, state = "ready"): Schemas["VersionDetailOut"] {
  const num = Number(id.slice(1));
  const picked = [1, 0, 2][num - 1];
  const scores = [
    { mood_adherence: 8.6, genre_adherence: 8.9, structural_coherence: 8.1, reference_adherence: 7.4, vocal_quality: 7.2 },
    { mood_adherence: 7.8, genre_adherence: 8.4, structural_coherence: 7.0, reference_adherence: 8.8, vocal_quality: 7.9 },
    { mood_adherence: 6.4, genre_adherence: 7.6, structural_coherence: 7.8, reference_adherence: 6.1, vocal_quality: 8.7 },
  ];
  const overall = [8.3, 7.9, 7.3];
  const takes = [0, 1, 2].map((i) => ({
    id: `t${num > 1 ? 2 : 1}-${i}`, index: i, duration_s: 190, scores: scores[i], overall_score: overall[i],
    critique: CRITIQUES[i], audio_url: wav || null, audio_removed: false,
  }));
  const chorus = num >= 2 ? 1 : 0.85;
  return {
    id, version_number: num, kind: num === 1 ? "create" : "regenerate", entry_stage: (["direction", "blueprint", "selection"] as const)[num - 1],
    created_at: minutesAgo(40), takes, selected_index: picked, selection_reason: num === 3 ? "user_choice" : "top_score", ranking: [0, 1, 2],
    brief: { genre: "synth-pop", moods: ["melancholic", "nocturnal", "driving"], vocal_style: "close, breathy female" },
    plan: {
      bpm: 104, key: "F minor", time_signature: "4/4",
      sections: [
        { name: "Intro", kind: "intro", duration_s: 14, energy: 0.25 },
        { name: "Verse 1", kind: "verse", duration_s: 28, energy: 0.45 },
        { name: "Pre-chorus", kind: "pre_chorus", duration_s: 14, energy: 0.6 },
        { name: "Chorus", kind: "chorus", duration_s: 28, energy: chorus * 0.9 },
        { name: "Verse 2", kind: "verse", duration_s: 28, energy: 0.5 },
        { name: "Chorus", kind: "chorus", duration_s: 28, energy: chorus * 0.92 },
        { name: "Bridge", kind: "bridge", duration_s: 18, energy: 0.35 },
        { name: "Final chorus", kind: "chorus", duration_s: num >= 2 ? 36 : 28, energy: chorus },
        { name: "Outro", kind: "outro", duration_s: 12, energy: 0.2 },
      ],
      notes: num >= 2
        ? "Chorus doubled with a wider synth stack; the final chorus runs eight bars longer before the outro."
        : "Verse stays sparse so the chorus can open up; the bridge drops to pads and vocal only.",
    },
    mix: { notes: "Vocal forward and dry in the verses, a long plate on the chorus. Bass sidechained lightly to the kick.", stems: [] },
    master: { target_lufs: -14, measured_lufs: -14.2, notes: "Gentle glue compression and a soft top-end lift." },
    // Sample voice notes (D-192): the disclosure text is the API's own wording.
    voice: state === "voice" ? { converter: "applio", separator: "demucs", disclosure: "Vocals: AI-converted to the owner's own voice. Music: AI-generated." } : null,
    voice_failed: state === "voicefailed" ? "the voice model didn't answer in time" : null,
  };
}

const noop = () => () => {};

function useSampleWav(): string {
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
    const s = (Math.sin(2 * Math.PI * 174.6 * t) + Math.sin(2 * Math.PI * 207.7 * t) + Math.sin(2 * Math.PI * 261.6 * t)) / 3;
    v.setInt16(44 + i * 2, s * env * 0.5 * 32767, true);
  }
  return URL.createObjectURL(new Blob([buf], { type: "audio/wav" }));
}

function Preview() {
  const params = useSearchParams();
  const state = params.get("state") ?? "ready";
  const wav = useSampleWav();
  const data = song(state, wav);
  const [selected, setSelected] = useState(params.get("v") ? `v${params.get("v")}` : (data.current_version_id ?? null));
  const credits = state === "short" ? 0 : 142;

  return (
    <div className="flex h-dvh overflow-hidden">
      <AppRailView pathname="/library" me={{ credits, plan: "pro" }} showAccount={false} />
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden max-sm:pb-16">
        <p className="shrink-0 bg-n6 px-8 py-1.5 text-xs text-n2">Design preview with sample data. Not a real song.</p>
        <div className="min-h-0 flex-1">
          <SongView
            song={data}
            selectedVersionId={selected}
            onSelectVersion={setSelected}
            version={{
              data: selected && state !== "error" ? versionDetail(selected, wav, state) : undefined,
              loading: false,
              error: state === "error",
              onRetry: () => {},
            }}
            generation={generation(state)}
            me={{ credits, costs: COSTS }}
            retry={{ run: () => {}, pending: false, error: null }}
            onQuote={async (instruction) => {
              await sleep(700);
              return /mix|reverb|louder|vocal level/i.test(instruction)
                ? { entry_stage: "mixing", rationale: "", credits: 1 }
                : { entry_stage: "blueprint", rationale: "", credits: 5 };
            }}
            onRevise={() => sleep(600)}
            onUseTake={() => sleep(600)}
          />
        </div>
      </main>
    </div>
  );
}

export default function SongPreviewPage() {
  return (
    <Suspense>
      <Preview />
    </Suspense>
  );
}
