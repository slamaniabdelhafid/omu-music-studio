/**
 * Microphone recording for the Studio (D-118), on the playback engine's own AudioContext so a
 * take and the music it was sung over share one clock.
 *
 * mic → input gain → meter (and, if asked, headphone monitoring) → AudioWorklet capture
 *
 * Browser processing is switched off (echo cancellation, noise suppression, auto gain): a singer's
 * voice is not a phone call. Latency: what you hear is late by the output latency, and what the
 * mic captures reaches the page late by the input latency, so a take is placed earlier by their
 * sum (as far as the browser reports it) plus a manual offset. Never zero: the settings say so.
 */

export type MicDevice = { id: string; label: string };

export async function listMics(): Promise<MicDevice[]> {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const all = await navigator.mediaDevices.enumerateDevices();
  return all.filter((d) => d.kind === "audioinput").map((d, i) => ({ id: d.deviceId, label: d.label || `Microphone ${i + 1}` }));
}

export function micError(err: unknown): string {
  const name = err instanceof DOMException ? err.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") return "Microphone access was refused. Allow it in the browser’s address bar (the camera/microphone icon), then try again.";
  if (name === "NotFoundError" || name === "OverconstrainedError") return "No microphone was found. Plug one in, then try again.";
  if (name === "NotReadableError") return "The microphone is busy or unavailable (another app may be using it).";
  if (!window.isSecureContext) return "The browser only allows the microphone on a secure page (https or localhost).";
  return `The microphone couldn’t start${err instanceof Error ? `: ${err.message}` : "."}`;
}

export class Mic {
  readonly ctx: AudioContext;
  stream: MediaStream | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  readonly gain: GainNode;
  readonly meter: AnalyserNode;
  private monitor: GainNode;
  private node: AudioWorkletNode | null = null;
  private chunks: Float32Array[] = [];
  private finished: ((s: Float32Array) => void) | null = null;
  // One number per take (D-179): the worklet tags its blocks with it, so a late block or end of
  // the last take is never mixed into the next one.
  private session = 0;
  private stopping: Promise<Float32Array> | null = null;
  onEnded: (() => void) | null = null;
  private scratch = new Float32Array(2048);

  constructor(ctx: AudioContext) {
    this.ctx = ctx;
    this.gain = ctx.createGain();
    this.meter = ctx.createAnalyser();
    this.meter.fftSize = 2048;
    this.monitor = ctx.createGain();
    this.monitor.gain.value = 0;
    this.gain.connect(this.meter);
    this.gain.connect(this.monitor).connect(ctx.destination);
  }

  async open(deviceId?: string): Promise<void> {
    this.close();
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        deviceId: deviceId ? { exact: deviceId } : undefined,
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
        channelCount: 1,
      },
    });
    this.stream.getAudioTracks().forEach((t) => (t.onended = () => this.onEnded?.()));
    this.source = this.ctx.createMediaStreamSource(this.stream);
    this.source.connect(this.gain);
    if (!this.node) {
      await this.ctx.audioWorklet.addModule("/worklets/recorder-worklet.js");
      this.node = new AudioWorkletNode(this.ctx, "omu-recorder", { numberOfInputs: 1, numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit" });
      this.node.port.onmessage = this.onWorklet;
    }
    this.gain.connect(this.node);
    await this.ctx.resume();
  }

  setGainDb(db: number): void {
    this.gain.gain.setTargetAtTime(Math.pow(10, db / 20), this.ctx.currentTime, 0.01);
  }

  setMonitoring(on: boolean): void {
    this.monitor.gain.setTargetAtTime(on ? 1 : 0, this.ctx.currentTime, 0.01);
  }

  /** The input's peak level (0..1) right now. */
  level(): number {
    this.meter.getFloatTimeDomainData(this.scratch);
    let p = 0;
    for (let i = 0; i < this.scratch.length; i++) p = Math.max(p, Math.abs(this.scratch[i]));
    return p;
  }

  /** The latency the browser reports for this setup, in seconds (output + input). */
  reportedLatency(): number {
    const track = this.stream?.getAudioTracks()[0];
    const input = (track?.getSettings() as MediaTrackSettings & { latency?: number })?.latency ?? 0;
    const output = (this.ctx.outputLatency || 0) + (this.ctx.baseLatency || 0);
    return Math.max(0, input + output);
  }

  private onWorklet = (e: { data: unknown }): void => {
    const m = e.data as { type: string; samples?: Float32Array; session?: number };
    if (m.session !== this.session) return; // the last take's, arriving late
    if (m.type === "data" && m.samples) this.chunks.push(m.samples);
    if (m.type === "done") this.finish();
  };

  /** Hand the take over once: on the worklet's end, or the stop's own fallback. */
  private finish(): void {
    const out = concat(this.chunks);
    this.chunks = [];
    const f = this.finished;
    this.finished = null;
    this.stopping = null;
    f?.(out);
  }

  /** Start capturing at context time `at` (sample-accurate). */
  start(at: number): void {
    this.session += 1;
    this.chunks = [];
    this.finished = null;
    this.stopping = null;
    this.node?.port.postMessage({ cmd: "start", at, session: this.session });
  }

  /** Stop and get every sample captured since `start`. */
  stop(): Promise<Float32Array> {
    if (this.stopping) return this.stopping; // stopped twice (Space and a button): one take
    const session = this.session;
    this.stopping = new Promise((resolve) => {
      this.finished = resolve;
      this.node?.port.postMessage({ cmd: "stop", at: this.ctx.currentTime });
      setTimeout(() => {
        // The worklet answers within a block; if the device vanished, hand over what arrived.
        // Only for this take: a later take has its own session and its own timer.
        if (this.session === session && this.finished === resolve) this.finish();
      }, 1500);
    });
    return this.stopping;
  }

  cancel(): void {
    this.node?.port.postMessage({ cmd: "cancel" });
    this.session += 1; // anything still coming for the cancelled take is ignored
    this.chunks = [];
    this.finished = null;
    this.stopping = null;
  }

  /** Everything this Mic added to the context, removed (the panel closed). */
  dispose(): void {
    this.close();
    this.node?.disconnect();
    this.node = null;
    this.gain.disconnect();
    this.monitor.disconnect();
  }

  close(): void {
    this.source?.disconnect();
    this.source = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
  }
}

function concat(chunks: Float32Array[]): Float32Array {
  const n = chunks.reduce((s, c) => s + c.length, 0);
  const out = new Float32Array(n);
  let o = 0;
  for (const c of chunks) {
    out.set(c, o);
    o += c.length;
  }
  return out;
}

/** Count-in clicks: `beats` short blips, one per beat, ending at context time `end`. */
/** Schedule the count-in clicks; returns a function that silences any still unplayed (a take
 * stopped or cancelled during the count-in must not keep clicking). */
export function scheduleCountIn(ctx: AudioContext, end: number, beats: number, beatSeconds: number): () => void {
  const oscs: OscillatorNode[] = [];
  for (let i = 0; i < beats; i++) {
    const t = end - (beats - i) * beatSeconds;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.frequency.value = i === 0 ? 1500 : 1000;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(0.4, t + 0.002);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.06);
    osc.connect(g).connect(ctx.destination);
    osc.start(t);
    osc.stop(t + 0.08);
    oscs.push(osc);
  }
  return () => {
    for (const o of oscs) {
      try {
        o.stop();
      } catch {
        /* already done */
      }
      o.disconnect();
    }
  };
}
