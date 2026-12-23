"use client";

import { Sparkle, X } from "@phosphor-icons/react";
import { useEffect, useRef, useState } from "react";
import type { StudioAsset, useStudioJobs } from "@/lib/daw/api";
import {
  addVersion,
  findClip,
  setClip,
  uid,
  type Clip,
  type Operation,
  type ProjectDoc,
} from "@/lib/daw/model";
import { clock } from "./theme";

/** What each operation is, honestly (apps/api/src/omu/studio/process.py, D-135): signal
 * processing measured on your audio; "AI Mix" asks the AI model only when one is set up. */
const OPS: { op: Operation; label: string; kind: string; what: string }[] = [
  { op: "clean", label: "Clean vocals", kind: "DSP", what: "Reduces steady background noise and hum, tames harsh “s” sounds, cuts rumble and boxiness." },
  { op: "enhance", label: "Enhance vocals", kind: "DSP", what: "Evens out the level, adds presence and air, a little warmth, and a steady loudness." },
  { op: "ai_mix", label: "AI Mix vocal with instrumental", kind: "AI-assisted or DSP", what: "Measures your vocal against the song’s instrumental and builds a chain for this song: EQ, compression, de-essing, reverb, delay, level. The result says whether the AI model chose the settings or rules did." },
  { op: "ai_master", label: "AI Master recording", kind: "DSP", what: "Brings the recording to the song’s loudness under a ceiling, with a gentle tone balance. Every setting comes from measurements." },
];

type Props = {
  doc: ProjectDoc;
  trackId: string;
  clip: Clip;
  edit: (fn: (d: ProjectDoc) => ProjectDoc, group?: string | null) => void;
  seal: () => void;
  projectId: string;
  jobs: ReturnType<typeof useStudioJobs>;
  saveNow: () => Promise<boolean>;
  onAssets: (a: StudioAsset[]) => void;
  onClose: () => void;
  /** Results and failures also go here: the panel may be closed before the job ends. */
  onNotice?: (text: string) => void;
  /** A processing chosen in the right-click menu: run it at once. */
  autoRun?: { op: Operation; nonce: number } | null;
  onAutoRunDone?: () => void;
};

/** One clip: name, volume, fades; processing into new versions, compared with the original. */
export function ClipPanel(p: Props) {
  const { clip } = p;
  const [busy, setBusy] = useState<Operation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [phase, setPhase] = useState<string>("");
  const [started, setStarted] = useState(0);
  const [now, setNow] = useState(0);
  useEffect(() => {
    if (!busy) return;
    const t = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(t);
  }, [busy]);
  const active = clip.versions.find((v) => v.id === clip.active_version);
  const ran = useRef<number | null>(null);
  const running = useRef(false);
  useEffect(() => {
    // Each right-click choice is a new request (its own nonce): run it once, then clear it.
    if (!p.autoRun || ran.current === p.autoRun.nonce) return;
    ran.current = p.autoRun.nonce;
    const op = p.autoRun.op;
    p.onAutoRunDone?.();
    void process(op);
  });

  async function process(op: Operation) {
    // A ref, not the busy state: a click right after the menu's auto-run would still see the old
    // state and start the same job twice (CI caught it).
    if (running.current) return;
    running.current = true;
    setBusy(op);
    setError(null);
    setSummary(null);
    setPhase("Saving the project…");
    setStarted(Date.now());
    setNow(Date.now());
    try {
      if (!(await p.saveNow()))
        throw new Error("save the project first (it couldn’t be saved)");
      const job = await p.jobs.run(p.projectId, "process", { clip_id: clip.id, operation: op }, (j) =>
        setPhase(j.status === "queued" ? "Waiting for the worker…" : "Processing on your server…"),
      );
      if (job.status !== "done")
        throw new Error(job.error ?? "processing failed");
      const assetId = String(job.result.asset_id);
      p.onAssets(Object.values(job.assets ?? {}));
      const label = String(job.result.label ?? op);
      const text = String(job.result.summary ?? "");
      p.edit((d) =>
        findClip(d, clip.id)
          ? addVersion(d, clip.id, {
              id: uid(),
              asset_id: assetId,
              operation: op,
              label,
              summary: text.slice(0, 2000),
            })
          : d,
      );
      setSummary(text);
      p.onNotice?.(`${label}: done for “${clip.name}”.`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "processing failed";
      setError(msg);
      p.onNotice?.(`${OPS.find((o) => o.op === op)?.label ?? "Processing"} failed for “${clip.name}”: ${msg}`);
    } finally {
      running.current = false;
      setBusy(null);
    }
  }

  return (
    <aside
      aria-label="Clip"
      data-testid="clip-panel"
      className="flex w-[22rem] shrink-0 flex-col overflow-y-auto border-l border-n6 bg-surface-2 text-ui"
    >
      <div className="flex items-center justify-between border-b border-n6 px-4 py-3">
        <h2 className="truncate font-semibold">{clip.name}</h2>
        <button
          type="button"
          aria-label="Close"
          onClick={p.onClose}
          className="grid size-7 place-items-center rounded hover:bg-n6"
        >
          <X aria-hidden size={16} />
        </button>
      </div>
      <div className="flex flex-col gap-3 p-4">
        <label className="flex flex-col gap-1 text-n2">
          Name
          <input
            defaultValue={clip.name}
            maxLength={80}
            aria-label="Clip name"
            onBlur={(e) => {
              const value = e.currentTarget.value;
              p.edit((d) => setClip(d, clip.id, { name: value || clip.name }));
            }}
            onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
            className="h-8 rounded-md border border-n6 bg-surface-0/40 px-2 text-n1"
          />
        </label>
        <p className="text-caption text-n3">
          {clock(clip.start)} – {clock(clip.start + clip.duration)} · from{" "}
          {clip.offset.toFixed(2)} s into its source
        </p>
        <label className="flex flex-col gap-1 text-n2">
          Clip volume: {clip.gain_db > 0 ? "+" : ""}
          {clip.gain_db.toFixed(1)} dB
          <input
            type="range"
            aria-label="Clip volume"
            min={-24}
            max={12}
            step={0.5}
            value={clip.gain_db}
            onChange={(e) => {
              const v = Number(e.currentTarget.value);
              p.edit(
                (d) => setClip(d, clip.id, { gain_db: v }),
                `cg:${clip.id}`,
              );
            }}
            onPointerUp={p.seal}
            className="daw-range"
          />
        </label>
        <div className="grid grid-cols-2 gap-3">
          <label className="flex flex-col gap-1 text-n2">
            Fade in: {clip.fade_in.toFixed(2)} s
            <input
              type="range"
              aria-label="Fade in"
              min={0}
              max={Math.min(10, clip.duration)}
              step={0.05}
              value={clip.fade_in}
              onChange={(e) => {
                const v = Number(e.currentTarget.value);
                p.edit(
                  (d) => setClip(d, clip.id, { fade_in: v }),
                  `fi:${clip.id}`,
                );
              }}
              onPointerUp={p.seal}
              className="daw-range"
            />
          </label>
          <label className="flex flex-col gap-1 text-n2">
            Fade out: {clip.fade_out.toFixed(2)} s
            <input
              type="range"
              aria-label="Fade out"
              min={0}
              max={Math.min(10, clip.duration)}
              step={0.05}
              value={clip.fade_out}
              onChange={(e) => {
                const v = Number(e.currentTarget.value);
                p.edit(
                  (d) => setClip(d, clip.id, { fade_out: v }),
                  `fo:${clip.id}`,
                );
              }}
              onPointerUp={p.seal}
              className="daw-range"
            />
          </label>
        </div>
      </div>

      <div className="border-t border-n6 p-4">
        <h3 className="label mb-1 flex items-center gap-1.5">
          <Sparkle aria-hidden size={13} /> Vocal processing
        </h3>
        <p className="mb-3 text-caption text-n3">Each result is a new version; your original is never changed, and Ctrl+Z takes a step back. Processing improves the sound, not the singing (no pitch or timing fixes).</p>
        <div className="flex flex-col gap-2">
          {OPS.map(({ op, label, kind, what }) => (
            <button
              key={op}
              type="button"
              data-testid={`process-${op}`}
              disabled={busy !== null}
              onClick={() => void process(op)}
              className="rounded-md border border-n6 bg-n8 p-2.5 text-left transition-colors duration-(--duration-fast) hover:border-vocal/60 disabled:opacity-50"
            >
              <span className="flex items-center justify-between gap-2">
                <span className="font-semibold text-n1">{label}</span>
                <span className="shrink-0 rounded-sm border border-n5 px-1.5 text-micro text-n3" title={kind === "DSP" ? "DSP: signal processing measured on your audio; no AI model" : "The AI model picks the settings when one is set up; otherwise rules do (DSP)"}>
                  {kind}
                </span>
              </span>
              <span className="mt-0.5 block text-caption text-n3">{what}</span>
            </button>
          ))}
        </div>
        {busy && (
          <div data-testid="process-progress" className="mt-3 rounded-md border border-n6 bg-surface-1 p-2.5">
            <p className="flex justify-between text-caption text-n2">
              <span role="status">
                {OPS.find((o) => o.op === busy)?.label}: {phase}
              </span>
              <span aria-hidden className="text-n3 tabular-nums">{Math.max(0, Math.round((now - started) / 1000))} s</span>
            </p>
            <div aria-hidden className="mt-2 h-1 overflow-hidden rounded-full bg-n6">
              <div className="daw-skeleton h-full w-full" />
            </div>
          </div>
        )}
        {error && (
          <p role="alert" className="mt-2 text-caption text-alert">
            {error}
          </p>
        )}
        {summary && <p className="mt-2 rounded-md bg-surface-0/40 p-2 text-caption whitespace-pre-line text-n2">{summary}</p>}
      </div>

      <div className="border-t border-n6 p-4">
        <h3 className="label mb-2">What plays</h3>
        <div role="radiogroup" aria-label="Which version plays" className="flex flex-col gap-1" data-testid="versions">
          <label className={`flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 ${!clip.active_version ? "bg-n6 text-n1" : "text-n2 hover:bg-n7"}`}>
            <input type="radio" name="ver" checked={!clip.active_version} onChange={() => p.edit((d) => setClip(d, clip.id, { active_version: null }))} className="accent-vocal" />
            Original
          </label>
          {clip.versions.map((v) => (
            <label key={v.id} className={`flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 ${clip.active_version === v.id ? "bg-n6 text-n1" : "text-n2 hover:bg-n7"}`} title={v.summary}>
              <input type="radio" name="ver" checked={clip.active_version === v.id} onChange={() => p.edit((d) => setClip(d, clip.id, { active_version: v.id }))} className="accent-vocal" />
              {v.label}
            </label>
          ))}
        </div>
        {clip.versions.length > 0 && <p className="mt-2 text-caption text-n3">Switch while it plays to hear the difference at the same moment.</p>}
        {active && (
          <label className="mt-3 flex flex-col gap-1 text-n2">
            Intensity: {Math.round(clip.intensity * 100)}% processed
            <input
              type="range"
              aria-label="Processing intensity"
              min={0}
              max={1}
              step={0.01}
              value={clip.intensity}
              onChange={(e) => {
                const v = Number(e.currentTarget.value);
                p.edit((d) => setClip(d, clip.id, { intensity: v }), `int:${clip.id}`);
              }}
              onPointerUp={p.seal}
              className="daw-range"
              style={{ ["--daw-accent" as string]: "var(--color-vocal)" }}
            />
            <span className="text-caption text-n3">A blend of the original and the processed version, heard live and in the export alike.</span>
          </label>
        )}
      </div>
    </aside>
  );
}
