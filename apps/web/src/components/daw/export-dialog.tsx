"use client";

import { CheckCircle, DownloadSimple } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import type { StudioJob, useStudioJobs } from "@/lib/daw/api";

const FORMATS = [
  { id: "wav", label: "WAV", detail: "24-bit, lossless: for keeping and for mastering elsewhere" },
  { id: "mp3", label: "MP3", detail: "about 160 kbit/s: small, for sharing and phones" },
] as const;

/** Export (D-135): the server renders the saved project from the full-quality originals (WAV or
 * MP3, optionally every track on its own); progress while it works, the files when it is done. */
export function ExportDialog({ projectId, jobs, saveNow, onClose }: { projectId: string; jobs: ReturnType<typeof useStudioJobs>; saveNow: () => Promise<boolean>; onClose: () => void }) {
  const [format, setFormat] = useState<"wav" | "mp3">("wav");
  const [stems, setStems] = useState(false);
  const [state, setState] = useState<"idle" | "working" | "done" | "error">("idle");
  const [job, setJob] = useState<StudioJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [started, setStarted] = useState(0);
  const [now, setNow] = useState(0);
  useEffect(() => {
    if (state !== "working") return;
    const t = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(t);
  }, [state]);

  async function go() {
    setState("working");
    setError(null);
    setJob(null);
    setStarted(Date.now());
    setNow(Date.now());
    try {
      if (!(await saveNow())) throw new Error("the project couldn’t be saved first");
      const out = await jobs.run(projectId, "export", { format, stems }, setJob);
      if (out.status !== "done") throw new Error(out.error ?? "the render failed");
      setJob(out);
      setState("done");
    } catch (err) {
      setError(err instanceof Error ? err.message : "the render failed");
      setState("error");
    }
  }

  const files = job?.status === "done" ? Object.values(job.assets ?? {}) : [];
  const mixId = job?.result?.mix_asset_id as string | undefined;
  const working = state === "working";
  return (
    <Dialog
      title="Export"
      onClose={onClose}
      width="30rem"
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={onClose}>
            {state === "idle" || state === "error" ? "Cancel" : "Close"}
          </Button>
          <Button variant="primary" size="sm" data-testid="export-go" onClick={() => void go()} disabled={working}>
            <DownloadSimple aria-hidden weight="bold" /> {state === "done" ? "Export again" : working ? "Rendering…" : "Export"}
          </Button>
        </>
      }
    >
      <div data-testid="export-dialog" className="flex flex-col gap-4">
        <p className="text-caption text-n3">
          Your server renders the saved arrangement from the full-quality originals: every clip at its place, fades, volumes, pan, effects, processed versions and the master limiter. Muted tracks stay out; solo works as in playback.
        </p>
        <fieldset disabled={working} className="flex flex-col gap-2">
          <legend className="label mb-2">Format</legend>
          {FORMATS.map((f) => (
            <label key={f.id} className={`flex cursor-pointer items-start gap-2.5 rounded-md border px-3 py-2 ${format === f.id ? "border-n4 bg-n7" : "border-n6 hover:bg-n8"}`}>
              <input type="radio" name="format" checked={format === f.id} onChange={() => setFormat(f.id)} className="mt-1 accent-white" />
              <span>
                <span className="font-semibold text-n1">{f.label}</span> <span className="text-caption text-n3">{f.detail}</span>
              </span>
            </label>
          ))}
          <label className="mt-1 flex cursor-pointer items-start gap-2.5 px-1">
            <input type="checkbox" checked={stems} onChange={(e) => setStems(e.currentTarget.checked)} className="mt-1 accent-white" />
            <span>
              Also every track on its own <span className="text-caption text-n3">(WAV stems, each with its effects, volume and pan)</span>
            </span>
          </label>
        </fieldset>
        {working && (
          <div className="rounded-md border border-n6 bg-surface-1 p-3">
            <p className="flex justify-between text-caption text-n2">
              <span role="status">{job?.status === "queued" ? "Waiting for the worker…" : job ? "Rendering on your server…" : "Saving the project…"}</span>
              <span aria-hidden className="text-n3 tabular-nums">{Math.max(0, Math.round((now - started) / 1000))} s</span>
            </p>
            <div aria-hidden className="mt-2 h-1 overflow-hidden rounded-full bg-n6">
              <div className="daw-skeleton h-full w-full" />
            </div>
            <p className="mt-2 text-caption text-n3">You can close this: it keeps rendering on your server, and the files appear in Storage.</p>
          </div>
        )}
        {error && <Banner tone="error">Export failed: {error}. Nothing was lost; try again.</Banner>}
        {state === "done" && (
          <div className="flex flex-col gap-2">
            <p role="status" className="flex items-center gap-2 font-semibold text-n1">
              <CheckCircle aria-hidden size={18} weight="fill" className="text-inst" /> Ready. Your files:
            </p>
            <ul className="flex flex-col gap-1" data-testid="export-files">
              {files
                .sort((a) => (a.id === mixId ? -1 : 1))
                .map((a) => (
                  <li key={a.id}>
                    <a href={a.url} download className="flex items-center gap-2 rounded-md border border-n6 px-3 py-2 text-n1 transition-colors duration-(--duration-fast) hover:bg-n7">
                      <DownloadSimple aria-hidden size={16} /> <span className="flex-1">{a.label}</span>
                      {a.duration_s ? <span className="text-caption text-n3 tabular-nums">{a.duration_s.toFixed(1)} s</span> : null}
                    </a>
                  </li>
                ))}
            </ul>
            <p className="text-caption text-n3">They are kept on your server too (Storage).</p>
          </div>
        )}
      </div>
    </Dialog>
  );
}
