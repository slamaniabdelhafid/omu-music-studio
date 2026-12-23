"use client";

import { CheckCircle, Headphones, Microphone, Play, Record, Stop, Trash, Warning, X } from "@phosphor-icons/react";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Select } from "@/components/ui/field";
import { useEffect, useRef, useState } from "react";
import type { Engine } from "@/lib/daw/engine";
import { addTake, beatSeconds, deleteClips, deleteTrack, setTrack, takes, type ProjectDoc } from "@/lib/daw/model";
import { Mic, listMics, micError, scheduleCountIn, type MicDevice } from "@/lib/daw/recorder";
import { encodeWav } from "@/lib/daw/wav";
import { REC, clock } from "./theme";

export type RecordingResult = { wav: Blob; buffer: AudioBuffer; take: number; place: (d: ProjectDoc, assetId: string) => ProjectDoc };

type Props = {
  engine: Engine;
  doc: ProjectDoc;
  edit: (fn: (d: ProjectDoc) => ProjectDoc, group?: string | null) => void;
  onClose: () => void;
  onRecorded: (r: RecordingResult) => Promise<unknown>;
  onState: (s: { active: boolean; start: number; seconds: number; trackId: string | null }) => void;
  position: () => number;
  playing: boolean;
  /** The Studio's way to stop a take from outside the panel (the toolbar, Space). */
  registerStop?: (stop: (() => void) | null) => void;
};

export function RecordPanel(p: Props) {
  const mic = useRef<Mic | null>(null);
  const engine = p.engine;
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [devices, setDevices] = useState<MicDevice[]>([]);
  const [device, setDevice] = useState<string>("");
  const [gainDb, setGainDb] = useState(0);
  const [monitor, setMonitor] = useState(false);
  const [countIn, setCountIn] = useState(1); // bars
  const [state, setState] = useState<"idle" | "counting" | "recording" | "saving">("idle");
  const [clipping, setClipping] = useState(false);
  const [heardLevel, setHeardLevel] = useState(false); // step 2 is done once the voice reached the meter
  const [countLeft, setCountLeft] = useState(0);
  const [madeHere, setMadeHere] = useState(0); // takes recorded since the panel opened
  const cancelCountIn = useRef<(() => void) | null>(null);
  const [askDelete, setAskDelete] = useState<{ clipId: string; trackId: string; name: string } | null>(null);
  const meterEl = useRef<HTMLDivElement>(null);
  const scope = useRef<HTMLCanvasElement>(null);
  const run = useRef<{ pos0: number; t0: number; latency: number } | null>(null);
  const timer = useRef<number | null>(null);
  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);
  const [latency, setLatency] = useState(0);
  const onStateRef = useRef(p.onState);
  const stopRef = useRef<() => void>(() => {});
  useEffect(() => {
    onStateRef.current = p.onState;
    stopRef.current = () => void stop();
  });
  const { registerStop } = p;
  useEffect(() => {
    registerStop?.(() => stopRef.current());
    return () => registerStop?.(null);
  }, [registerStop]);

  async function enable(id?: string) {
    setError(null);
    try {
      if (!mic.current) mic.current = new Mic(p.engine.ctx);
      mic.current.onEnded = () => {
        setError("The microphone was disconnected. What was recorded so far is kept.");
        setReady(false);
        if (stateRef.current === "recording") void stop();
      };
      await mic.current.open(id || undefined);
      mic.current.setGainDb(gainDb);
      mic.current.setMonitoring(monitor);
      setLatency(mic.current.reportedLatency());
      setReady(true);
      setDevices(await listMics());
    } catch (err) {
      setReady(false);
      setError(micError(err));
    }
  }

  useEffect(() => {
    const onChange = () => void listMics().then(setDevices);
    navigator.mediaDevices?.addEventListener?.("devicechange", onChange);
    return () => {
      navigator.mediaDevices?.removeEventListener?.("devicechange", onChange);
      mic.current?.cancel();
      mic.current?.dispose();
      engine.setRecording(false);
      if (timer.current) window.clearInterval(timer.current);
      cancelCountIn.current?.();
      if (run.current) {
        // Closed in the middle of a take (navigating away): the transport stops too, and the
        // Studio leaves its recording state (Phase 3 review B-1).
        run.current = null;
        engine.pause();
        onStateRef.current({ active: false, start: 0, seconds: 0, trackId: null });
      }
    };
  }, [engine]);

  // The input meter and a live picture of the input while the panel is open.
  useEffect(() => {
    let raf = 0;
    let hot = 0;
    const draw = () => {
      const m = mic.current;
      if (m && ready) {
        const lv = m.level();
        if (meterEl.current) meterEl.current.style.width = `${Math.min(100, lv <= 0 ? 0 : ((20 * Math.log10(lv) + 48) / 48) * 100)}%`;
        if (lv >= 0.99) hot = performance.now();
        if (lv > 0.05) setHeardLevel(true);
        setClipping(performance.now() - hot < 1500);
        const c = scope.current;
        const g = c?.getContext("2d");
        if (c && g) {
          const w = c.width;
          const h = c.height;
          const img = g.getImageData(1, 0, w - 1, h);
          g.putImageData(img, 0, 0);
          g.fillStyle = "#0b0e12";
          g.fillRect(w - 1, 0, 1, h);
          g.fillStyle = stateRef.current === "recording" ? REC : "#ff8a5c";
          const a = Math.max(1, lv * h * 0.95);
          g.fillRect(w - 1, h / 2 - a / 2, 1, a);
        }
      }
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [ready]);

  async function record() {
    const m = mic.current;
    if (!m || !ready) return;
    setError(null);
    const ctx = p.engine.ctx;
    const pos0 = p.engine.position(); // the engine's own position: a seek just made counts
    const beat = beatSeconds(p.doc) ?? 0.5;
    const beats = countIn * p.doc.time_signature[0];
    const at = ctx.currentTime + 0.15 + beats * beat;
    cancelCountIn.current = beats ? scheduleCountIn(ctx, at, beats, beat) : null;
    p.engine.setRecording(true); // the loop doesn't wrap while recording: the take runs straight
    const t0 = p.engine.play(pos0, at);
    m.start(t0);
    run.current = { pos0, t0, latency: m.reportedLatency() };
    stateRef.current = beats ? "counting" : "recording";
    setState(stateRef.current);
    p.onState({ active: true, start: pos0, seconds: 0, trackId: null });
    setCountLeft(beats);
    timer.current = window.setInterval(() => {
      const secs = Math.max(0, ctx.currentTime - t0);
      setCountLeft(Math.max(0, Math.ceil((t0 - ctx.currentTime) / beat)));
      // The server takes up to 300 MB (24-bit mono): stop a little before, keeping the take.
      if (secs > (280e6 / (ctx.sampleRate * 3)) && stateRef.current === "recording") {
        setError("The take reached the longest length the server accepts, so it was stopped and kept.");
        void stopRef.current();
      }
      if (secs > 0 && stateRef.current === "counting") setState("recording");
      p.onState({ active: true, start: pos0, seconds: secs, trackId: null });
    }, 250);
  }

  async function stop() {
    const m = mic.current;
    const r = run.current;
    if (!m || !r) return;
    // Space, the toolbar and the panel can all stop a take: the first one does (D-179).
    if (stateRef.current === "saving") return;
    stateRef.current = "saving";
    if (timer.current) window.clearInterval(timer.current);
    cancelCountIn.current?.();
    setState("saving");
    const samples = await m.stop();
    p.engine.setRecording(false);
    p.engine.pause();
    p.onState({ active: false, start: 0, seconds: 0, trackId: null });
    run.current = null;
    const rate = p.engine.ctx.sampleRate;
    if (samples.length < rate * 0.05) {
      setState("idle");
      setError("Nothing was recorded (stopped during the count-in).");
      return;
    }
    const buffer = p.engine.ctx.createBuffer(1, samples.length, rate);
    buffer.copyToChannel(samples as Float32Array<ArrayBuffer>, 0);
    const wav = encodeWav([samples], rate, 24);
    const seconds = samples.length / rate; // the closure below keeps this, not the samples
    const shift = r.latency + p.doc.latency_ms / 1000;
    const n = Math.max(0, ...p.doc.tracks.flatMap((t) => t.clips.map((c) => c.take ?? 0))) + 1;
    setMadeHere((k) => k + 1);
    await p.onRecorded({ wav, buffer, take: n, place: (d, assetId) => addTake(d, assetId, r.pos0 - shift, seconds)[0] });
    setState("idle");
  }

  function cancel() {
    if (timer.current) window.clearInterval(timer.current);
    cancelCountIn.current?.();
    mic.current?.cancel();
    p.engine.setRecording(false);
    p.engine.pause();
    run.current = null;
    p.onState({ active: false, start: 0, seconds: 0, trackId: null });
    setState("idle");
  }

  const list = takes(p.doc);
  const busy = state !== "idle";
  const live = state === "counting" || state === "recording";
  const steps: [string, boolean][] = [
    ["Headphones on, then the microphone", ready],
    ["Your voice in the meter, out of the red", ready && heardLevel],
    ["Record: count-in, then sing", madeHere > 0],
  ];
  return (
    <aside aria-label="Record vocals" data-testid="record-panel" data-state={state} className={`flex w-[22rem] shrink-0 flex-col overflow-y-auto border-l bg-surface-2 text-ui max-sm:fixed max-sm:inset-x-0 max-sm:bottom-[76px] max-sm:z-20 max-sm:max-h-[62dvh] max-sm:w-auto max-sm:rounded-t-2xl max-sm:border-t max-sm:border-l-0 max-sm:shadow-2xl max-sm:shadow-black/70 ${live ? "border-rec" : "border-n6"}`}>
      {/* While recording the whole header is red: there is no doubt the microphone is live. */}
      <div className={`sticky top-0 z-10 flex items-center justify-between border-b px-4 py-3 ${live ? "border-rec bg-rec-strong text-white" : "border-n6 bg-surface-2"}`}>
        <h2 className="flex items-center gap-2 font-semibold">
          {live ? <span aria-hidden className="size-2.5 rounded-full bg-white motion-safe:animate-pulse" /> : <Microphone aria-hidden size={18} weight="fill" className="text-vocal" />}
          {state === "counting" ? "Get ready…" : state === "recording" ? "Recording" : "Record vocals"}
        </h2>
        <Button variant="tool" size="icon-sm" aria-label="Close" title="Close" onClick={p.onClose} disabled={busy} className={live ? "text-white" : ""}>
          <X aria-hidden />
        </Button>
      </div>
      <div className="flex flex-col gap-3 p-4">
        <ol aria-label="Steps" className="flex flex-col gap-1.5" data-testid="record-steps">
          {steps.map(([label, done], i) => (
            <li key={label} className={`flex items-center gap-2 text-small ${done ? "text-n1" : "text-n3"}`}>
              {done ? <CheckCircle aria-hidden size={16} weight="fill" className="text-inst" /> : <span aria-hidden className="grid size-4 place-items-center rounded-full border border-n5 text-micro">{i + 1}</span>}
              {label}
              <span className="sr-only">{done ? "(done)" : ""}</span>
            </li>
          ))}
        </ol>
        <p className="flex gap-2 rounded-md bg-warn/10 p-2.5 text-caption text-warn">
          <Headphones aria-hidden size={16} className="mt-0.5 shrink-0" /> Use headphones. Music from your speakers would be recorded along with your voice.
        </p>
        {!ready ? (
          <Button variant="primary" size="sm" className="rounded-md" data-testid="mic-on" onClick={() => void enable(device)}>
            <Microphone aria-hidden weight="fill" /> Turn on the microphone
          </Button>
        ) : (
          <>
            <label className="flex flex-col gap-1 text-n2">
              Microphone
              <Select
                size="compact"
                value={device}
                onChange={(e) => {
                  setDevice(e.currentTarget.value);
                  void enable(e.currentTarget.value);
                }}
                disabled={busy}
              >
                <option value="">Default microphone</option>
                {devices.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.label}
                  </option>
                ))}
              </Select>
            </label>
            <div>
              <div className="mb-1 flex justify-between text-caption text-n3">
                <span>Input level: sing your loudest line; it should stay out of the red</span>
                {clipping && (
                  <span className="flex items-center gap-1 text-alert" role="alert">
                    <Warning aria-hidden size={12} /> Too loud
                  </span>
                )}
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-n6">
                <div ref={meterEl} data-testid="input-meter" className="h-full w-0 rounded-full bg-gradient-to-r from-inst via-warn to-rec" />
              </div>
            </div>
            <label className="flex flex-col gap-1 text-n2">
              Input gain: {gainDb > 0 ? "+" : ""}
              {gainDb} dB
              <input
                type="range"
                min={-12}
                max={12}
                step={1}
                value={gainDb}
                onChange={(e) => {
                  const v = Number(e.currentTarget.value);
                  setGainDb(v);
                  mic.current?.setGainDb(v);
                }}
                className="daw-range"
                style={{ ["--daw-accent" as string]: REC }}
              />
            </label>
            <label className="flex items-center gap-2 text-n2">
              <input
                type="checkbox"
                checked={monitor}
                onChange={(e) => {
                  const on = e.currentTarget.checked;
                  setMonitor(on);
                  mic.current?.setMonitoring(on);
                }}
                className="accent-vocal"
              />
              Hear yourself (headphones only; adds a small delay)
            </label>
            <label className="flex items-center justify-between gap-2 text-n2">
              Count-in
              <Select size="compact" className="w-28" value={countIn} onChange={(e) => setCountIn(Number(e.currentTarget.value))} disabled={busy}>
                <option value={0}>Off</option>
                <option value={1}>1 bar</option>
                <option value={2}>2 bars</option>
              </Select>
            </label>
            <canvas ref={scope} width={300} height={44} className="h-11 w-full rounded-sm bg-surface-1" aria-hidden />
            {state === "counting" && (
              <p aria-hidden data-testid="count-in" className="text-center text-display font-semibold text-rec tabular-nums">
                {countLeft}
              </p>
            )}
            {/* Said once per change, not per beat (Phase 3 review S-5). */}
            <span role="status" className="sr-only">
              {state === "counting" ? "Counting in" : state === "recording" ? "Recording" : state === "saving" ? "Saving the take" : ""}
            </span>
            {state === "idle" ? (
              <Button data-testid="rec-start" onClick={() => void record()} className="rounded-md bg-rec-strong text-white hover:bg-rec-strong/85" size="md">
                <Record aria-hidden weight="fill" /> Record from {clock(p.position())}
              </Button>
            ) : (
              <div className="flex gap-2">
                {/* While recording, Stop is the biggest, reddest thing on screen (D-184). */}
                <Button size="lg" data-testid="rec-stop" onClick={() => void stop()} disabled={state === "saving"} className="flex-1 rounded-md border-transparent bg-rec-strong font-semibold text-white hover:bg-rec-strong/85 disabled:bg-n7 disabled:text-n2">
                  <Stop aria-hidden weight="fill" /> {state === "saving" ? "Saving…" : state === "counting" ? "Counting in…" : "Stop"}{state === "recording" && <span className="text-small font-normal opacity-90">(Space)</span>}
                </Button>
                <Button variant="outline" size="lg" onClick={cancel} disabled={state === "saving"} className="rounded-md" title="Stop and throw this take away">
                  Cancel
                </Button>
              </div>
            )}
            <p className="text-caption text-n3">
              The take starts where the playhead is and lands there on the timeline. Browser recording has some delay: OMU subtracts what the browser reports ({Math.round(latency * 1000)} ms) and your manual offset ({Math.round(p.doc.latency_ms)} ms, in Settings).
            </p>
          </>
        )}
        {error && (
          <p role="alert" className="text-caption text-alert">
            {error}
          </p>
        )}
      </div>
      <div className="border-t border-n6 p-4">
        <h3 className="label mb-2">Takes ({list.length})</h3>
        {list.length === 0 && <p className="text-caption text-n3">Your takes appear here, each on its own track. Keep them all: play one, solo it to compare, record a part again, delete the ones you don’t want.</p>}
        <ul className="flex flex-col gap-1.5" data-testid="takes">
          {list.map(({ track, clip }) => (
            <li key={clip.id} className="flex items-center gap-1 rounded-md bg-n7 px-2 py-1.5">
              <span className="min-w-0 flex-1 truncate">
                {clip.name} <span className="text-caption text-n3">· {clock(clip.start, false)} · {clip.duration.toFixed(1)} s</span>
              </span>
              <Button variant="tool" size="icon-sm" aria-label={`Play ${clip.name}`} title="Play from its start" onClick={() => p.engine.play(clip.start)}>
                <Play aria-hidden weight="fill" />
              </Button>
              <Button variant="tool" size="icon-sm" aria-pressed={track.solo} aria-label={`Solo ${clip.name}`} title="Solo: hear only this take (compare)" className={track.solo ? "bg-vocal text-black aria-pressed:bg-vocal aria-pressed:text-black" : ""} onClick={() => p.edit((d) => setTrack(d, track.id, { solo: !track.solo }))}>
                S
              </Button>
              <Button variant="tool" size="icon-sm" aria-pressed={track.mute} aria-label={`Mute ${clip.name}`} title="Mute this take" className={track.mute ? "bg-warn text-black aria-pressed:bg-warn aria-pressed:text-black" : ""} onClick={() => p.edit((d) => setTrack(d, track.id, { mute: !track.mute }))}>
                M
              </Button>
              <Button
                variant="tool"
                size="xs"
                title="Record this part again (a new take; this one stays)"
                aria-label={`Record ${clip.name} again`}
                disabled={!ready || busy}
                onClick={() => {
                  p.engine.seek(clip.start);
                  void record();
                }}
              >
                Again
              </Button>
              <Button variant="tool" size="icon-sm" aria-label={`Delete ${clip.name}`} title="Delete this take" className="text-alert hover:text-alert" onClick={() => setAskDelete({ clipId: clip.id, trackId: track.id, name: clip.name })}>
                <Trash aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      </div>
      {askDelete && (
        <ConfirmDialog
          title={`Delete ${askDelete.name}?`}
          confirm="Delete take"
          danger
          onCancel={() => setAskDelete(null)}
          onConfirm={() => {
            const { clipId, trackId } = askDelete;
            setAskDelete(null);
            // The take, not its whole track; an emptied "Take N" track goes too.
            p.edit((d) => {
              const out = deleteClips(d, [clipId]);
              const tr = out.tracks.find((x) => x.id === trackId);
              return tr && !tr.clips.length && /^Take \d+$/.test(tr.name) ? deleteTrack(out, tr.id) : out;
            });
          }}
        >
          Undo (Ctrl+Z) brings it back. The recording file stays on your server.
        </ConfirmDialog>
      )}
    </aside>
  );
}
