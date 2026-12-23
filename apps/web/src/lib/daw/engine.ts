/**
 * The Studio's playback engine (D-118): one AudioContext, one clock. Every clip is an
 * AudioBufferSourceNode scheduled on that clock, so all tracks stay sample-locked; the playhead
 * is derived from the same clock. Per track: clips → effects → volume → pan → mute/solo gate →
 * meter → master. Master: volume → limiter → meter → speakers. Same order and maths as the server
 * render (apps/api/src/omu/studio/render.py) for positions, offsets, fades, gain, volume, pan,
 * mute/solo and the processed-version crossfade; see effects.ts for the effects that only approximate.
 */
import { buildEffect, makeupCancelDb, type FxNode } from "./effects";
import { audibleTrackIds, endOf, type Clip, type ProjectDoc, type Track } from "./model";

const db = (x: number) => Math.pow(10, x / 20);
const LEAD = 0.06; // seconds between "play" and the first sample: room to schedule every clip

type TrackNodes = {
  input: GainNode;
  fx: FxNode[];
  fxKey: string;
  volume: GainNode;
  pan: StereoPannerNode;
  gate: GainNode;
  meter: AnalyserNode;
};

export type Level = { peak: number; clip: boolean };

const KNEE = 0.89; // -1 dBFS: below this the safety stage does nothing
const CEIL = 0.995; // what it never lets a sample reach past (just under full scale)
const SAFETY_RANGE = 4; // inputs up to 4x full scale (+12 dB) are shaped, not cut flat

/** The master's last stage (D-132): identity up to -1 dBFS, then a smooth curve that never passes
 * CEIL. The limiter before it (Web Audio's compressor) reacts in about a millisecond, so a sudden
 * peak could overshoot full scale and crackle at the speakers; this catches what it lets through.
 * The curve covers ±SAFETY_RANGE (the input is scaled down first), so loud overs bend instead of
 * flattening. The export is limited on the server (render.py's peak_limit). */
export function safetyCurve(n = 8193): Float32Array<ArrayBuffer> {
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const s = ((i / (n - 1)) * 2 - 1) * SAFETY_RANGE;
    const a = Math.abs(s);
    const y = a <= KNEE ? a : KNEE + (CEIL - KNEE) * Math.tanh((a - KNEE) / (CEIL - KNEE));
    out[i] = Math.sign(s) * y;
  }
  return out;
}

/** Every clip edge ramps over at least this (D-176): a clip with fade 0 that starts or ends
 * mid-waveform clicks. The server render uses the same (render.py DECLICK_S). */
export const DECLICK_S = 0.005;

/** The fades a clip really plays with: its own, or the short de-click ramp. */
export function edgeFades(c: Clip): [number, number] {
  const edge = Math.min(DECLICK_S, c.duration / 2);
  return [Math.max(c.fade_in, edge), Math.max(c.fade_out, edge)];
}

export function clipEnvelope(c: Clip, at: number): number {
  // The clip's gain (with fades) at `at` seconds into the clip; the server uses the same shape.
  const g = db(c.gain_db);
  const [fin, fout] = edgeFades(c);
  let k = 1;
  if (fin > 0 && at < fin) k = Math.min(k, at / fin);
  if (fout > 0 && at > c.duration - fout) k = Math.min(k, (c.duration - at) / fout);
  return g * Math.max(0, k);
}

function trackSignature(t: Track): string {
  return JSON.stringify(t.clips.map((c) => [c.id, c.asset_id, c.start, c.offset, c.duration, c.gain_db, c.fade_in, c.fade_out, c.active_version, c.intensity, c.versions.map((v) => v.asset_id)]));
}

export class Engine {
  readonly ctx: AudioContext;
  private master: GainNode;
  private limiter: DynamicsCompressorNode;
  private limiterTrim: GainNode;
  private masterMeter: AnalyserNode;
  private overMeter: AnalyserNode; // before the safety stage: does the mix go over?
  private safety: WaveShaperNode;
  private safetyIn: GainNode;
  private tracks = new Map<string, TrackNodes>();
  private buffers = new Map<string, AudioBuffer>();
  private loading = new Map<string, Promise<AudioBuffer>>();
  private sources: AudioScheduledSourceNode[] = [];
  private doc: ProjectDoc | null = null;
  private layout = "";
  private startedAt = 0; // context time of position `from`
  private from = 0;
  private paused = 0;
  playing = false;
  onEnded: (() => void) | null = null;

  /** `ctx`: tests pass an OfflineAudioContext to render the real chain faster than real time. */
  /** `ctx`: tests pass an OfflineAudioContext to render the real chain faster than real time;
   * `safety: false` leaves the last stage out so they can measure what reaches it. */
  constructor(ctx?: AudioContext | OfflineAudioContext, opts: { safety?: boolean } = {}) {
    this.ctx = (ctx ?? new AudioContext({ latencyHint: "interactive" })) as AudioContext;
    this.master = this.ctx.createGain();
    this.limiter = this.ctx.createDynamicsCompressor();
    this.masterMeter = this.ctx.createAnalyser();
    this.masterMeter.fftSize = 1024;
    this.limiterTrim = this.ctx.createGain();
    this.overMeter = this.ctx.createAnalyser();
    this.overMeter.fftSize = 1024;
    this.safetyIn = this.ctx.createGain();
    this.safetyIn.gain.value = 1 / SAFETY_RANGE;
    this.safety = this.ctx.createWaveShaper();
    this.safety.curve = safetyCurve();
    this.master.connect(this.limiter).connect(this.limiterTrim);
    this.limiterTrim.connect(this.overMeter);
    if (opts.safety === false) this.limiterTrim.connect(this.masterMeter).connect(this.ctx.destination);
    else this.limiterTrim.connect(this.safetyIn).connect(this.safety).connect(this.masterMeter).connect(this.ctx.destination);
  }

  // --- audio ------------------------------------------------------------------------------------

  has(assetId: string): boolean {
    return this.buffers.has(assetId);
  }

  buffer(assetId: string): AudioBuffer | undefined {
    return this.buffers.get(assetId);
  }

  /** Fetch and decode a file once; later calls reuse it. */
  load(assetId: string, url: string): Promise<AudioBuffer> {
    const hit = this.buffers.get(assetId);
    if (hit) return Promise.resolve(hit);
    let p = this.loading.get(assetId);
    if (!p) {
      p = fetch(url)
        .then((r) => {
          if (!r.ok) throw new Error(`audio download failed (${r.status})`);
          return r.arrayBuffer();
        })
        .then((data) => this.ctx.decodeAudioData(data))
        .then((buf) => {
          this.buffers.set(assetId, buf);
          return buf;
        })
        .finally(() => this.loading.delete(assetId));
      this.loading.set(assetId, p);
    }
    return p;
  }

  /** A buffer that is ready to play: a fresh recording, or a file the loader just decoded. If the
   * transport is running, the clips that use it join in at once, sample-aligned with the others
   * (D-130): pressing Play while audio still loads is never silent for good. */
  put(assetId: string, buf: AudioBuffer): void {
    const had = this.buffers.has(assetId);
    this.buffers.set(assetId, buf);
    // (In the last quarter second of a loop pass the next pass is already scheduled: it joins at
    // the pass after, which is rare enough not to complicate the clock for.)
    if (had || !this.playing || !this.doc || this.wrapAt !== null) return;
    // Never before the transport's own start (a count-in before a take): it joins on time.
    const t0 = Math.max(this.ctx.currentTime + LEAD, this.startedAt);
    const at = this.from + (t0 - this.startedAt);
    for (const t of this.doc.tracks) {
      const n = this.nodes(t);
      for (const c of t.clips) {
        const uses = c.asset_id === assetId || c.versions.some((v) => v.id === c.active_version && v.asset_id === assetId);
        if (uses) this.schedule(c, n, at, t0, assetId);
      }
    }
  }

  // --- the graph --------------------------------------------------------------------------------

  private nodes(t: Track): TrackNodes {
    let n = this.tracks.get(t.id);
    if (!n) {
      const input = this.ctx.createGain();
      // Mono takes become stereo L = R = x here, as the server's render does (to_rate), so the
      // StereoPannerNode uses its stereo law and centre is unity on both sides, as in the export.
      input.channelCount = 2;
      input.channelCountMode = "explicit";
      input.channelInterpretation = "speakers";
      const volume = this.ctx.createGain();
      const pan = this.ctx.createStereoPanner();
      const gate = this.ctx.createGain();
      const meter = this.ctx.createAnalyser();
      meter.fftSize = 1024;
      input.connect(volume);
      volume.connect(pan).connect(gate).connect(meter);
      gate.connect(this.master);
      n = { input, fx: [], fxKey: "", volume, pan, gate, meter };
      this.tracks.set(t.id, n);
    }
    return n;
  }

  private wireEffects(t: Track, n: TrackNodes): void {
    const key = JSON.stringify(t.effects);
    if (key === n.fxKey) return;
    n.input.disconnect();
    n.fx.forEach((f) => f.dispose());
    n.fx = t.effects.map((fx) => buildEffect(this.ctx, fx)).filter((f): f is FxNode => f !== null);
    let last: AudioNode = n.input;
    for (const f of n.fx) {
      last.connect(f.input);
      last = f.output;
    }
    last.connect(n.volume);
    n.fxKey = key;
  }

  /** Apply the document: volumes, pans, mute/solo and effects at once; clip changes reschedule. */
  setDoc(doc: ProjectDoc): void {
    this.doc = doc;
    const audible = audibleTrackIds(doc);
    const now = this.ctx.currentTime;
    for (const t of doc.tracks) {
      const n = this.nodes(t);
      this.wireEffects(t, n);
      n.volume.gain.setTargetAtTime(db(t.volume_db), now, 0.01);
      n.pan.pan.setTargetAtTime(t.pan, now, 0.01);
      n.gate.gain.setTargetAtTime(audible.has(t.id) ? 1 : 0, now, 0.005);
    }
    for (const [id, n] of this.tracks) {
      if (!doc.tracks.some((t) => t.id === id)) {
        n.gate.disconnect();
        n.fx.forEach((f) => f.dispose());
        this.tracks.delete(id);
      }
    }
    this.master.gain.setTargetAtTime(db(doc.master.volume_db), now, 0.01);
    this.limiter.threshold.value = doc.master.limiter ? doc.master.ceiling_db : 0;
    this.limiter.ratio.value = doc.master.limiter ? 20 : 1;
    this.limiter.knee.value = 0;
    this.limiter.attack.value = 0.001;
    this.limiter.release.value = 0.08;
    this.limiterTrim.gain.value = doc.master.limiter ? db(makeupCancelDb(doc.master.ceiling_db, 20)) : 1;
    const layout = doc.tracks.map(trackSignature).join("|");
    if (layout !== this.layout) {
      this.layout = layout;
      if (this.playing) this.play(this.position());
    }
  }

  // --- transport --------------------------------------------------------------------------------

  position(): number {
    if (!this.playing) return this.paused;
    if (this.wrapAt !== null && this.ctx.currentTime >= this.wrapAt) return this.wrapFrom + (this.ctx.currentTime - this.wrapAt);
    return Math.max(0, this.from + (this.ctx.currentTime - this.startedAt));
  }

  private stopSources(): void {
    this.sources.push(...this.passing);
    this.passing = [];
    for (const s of this.sources) {
      try {
        s.stop();
      } catch {
        /* already stopped */
      }
      s.disconnect();
    }
    this.sources = [];
  }

  /** Schedule clip `c` to play from position `from` at context time `t0`; with `only`, just the
   * part that plays that asset (a file that arrived after the others were scheduled). */
  private schedule(c: Clip, track: TrackNodes, from: number, t0: number, only?: string): void {
    const end = c.start + c.duration;
    if (end <= from) return;
    const into = Math.max(0, from - c.start);
    const when = t0 + Math.max(0, c.start - from);
    const left = c.duration - into;
    const env = this.ctx.createGain();
    env.connect(track.input);
    const [fin, fout] = edgeFades(c);
    env.gain.setValueAtTime(clipEnvelope(c, into), when);
    if (fin > 0 && into < fin) env.gain.linearRampToValueAtTime(clipEnvelope(c, fin), when + (fin - into));
    if (fout > 0) {
      const fadeStart = c.duration - fout;
      if (into < fadeStart) env.gain.setValueAtTime(clipEnvelope(c, fadeStart), when + (fadeStart - into));
      env.gain.linearRampToValueAtTime(0, when + left);
    }
    const version = c.versions.find((v) => v.id === c.active_version);
    const parts: [string, number][] = version ? [[c.asset_id, 1 - c.intensity], [version.asset_id, c.intensity]] : [[c.asset_id, 1]];
    for (const [id, weight] of parts) {
      const buf = this.buffers.get(id);
      if (!buf || weight <= 0 || (only !== undefined && id !== only)) continue;
      const src = this.ctx.createBufferSource();
      src.buffer = buf;
      const w = this.ctx.createGain();
      w.gain.value = weight;
      src.connect(w).connect(env);
      // Ended (played out or stopped): its gains go too, so loop passes don't pile up nodes.
      src.onended = () => {
        w.disconnect();
        env.disconnect();
      };
      src.start(when, c.offset + into, left);
      this.sources.push(src);
    }
  }

  /** Play from `from` seconds. `at` (a context time) starts it exactly then: recording uses it to
   * line the take up with the playback. Returns the context time of `from`. */
  play(from = this.paused, at?: number): number {
    if (!this.doc) return 0;
    if (!("startRendering" in this.ctx)) void this.ctx.resume().catch(() => {});
    this.stopSources();
    this.wrapAt = null;
    const t0 = Math.max(at ?? 0, this.ctx.currentTime + LEAD);
    for (const t of this.doc.tracks) {
      const n = this.nodes(t);
      for (const c of t.clips) this.schedule(c, n, from, t0);
    }
    this.from = from;
    this.startedAt = t0;
    this.playing = true;
    return t0;
  }

  pause(): void {
    if (!this.playing) return;
    this.paused = Math.max(0, this.position());
    this.wrapAt = null;
    this.playing = false;
    this.stopSources();
  }

  stop(): void {
    this.wrapAt = null;
    this.playing = false;
    this.paused = 0;
    this.stopSources();
  }

  seek(t: number): void {
    this.paused = Math.max(0, t);
    if (this.playing) this.play(this.paused);
  }

  /** Set while recording: the loop doesn't wrap then (the capture runs straight on). */
  private recording = false;

  setRecording(on: boolean): void {
    this.recording = on;
  }
  private wrapAt: number | null = null; // context time the next loop pass starts
  private wrapFrom = 0; // the loop start that pass was scheduled from
  private passing: AudioScheduledSourceNode[] = []; // the pass that ends at wrapAt

  /** Schedule the next loop pass ahead of time, sample-exact at the loop's end: no gap. */
  private scheduleWrap(doc: ProjectDoc): void {
    const at = this.startedAt + (doc.loop.end - this.from);
    for (const s of this.sources) {
      try {
        s.stop(at);
      } catch {
        /* already stopped */
      }
    }
    const old = this.sources;
    this.sources = [];
    for (const t of doc.tracks) {
      const n = this.nodes(t);
      for (const c of t.clips) this.schedule(c, n, doc.loop.start, at);
    }
    this.passing = old; // dropped at the wrap, so nodes don't pile up over a long loop
    this.wrapAt = at;
    this.wrapFrom = doc.loop.start;
  }

  /** Called every animation frame: loop wrap-around and the end of the song. Returns the position. */
  tick(): number {
    const doc = this.doc;
    if (this.playing && this.wrapAt !== null && this.ctx.currentTime >= this.wrapAt) {
      // the pass scheduled ahead has begun: the clock now counts from where it was scheduled
      this.from = this.wrapFrom;
      this.startedAt = this.wrapAt;
      this.wrapAt = null;
      for (const s of this.passing) s.disconnect();
      this.passing = [];
    }
    const pos = this.position();
    if (!this.playing || !doc) return pos;
    const looping = doc.loop.enabled && doc.loop.end - doc.loop.start > 0.05 && !this.recording;
    if (looping && this.wrapAt === null && pos < doc.loop.end && pos >= doc.loop.end - 0.25) this.scheduleWrap(doc);
    if (looping && this.wrapAt === null && pos >= doc.loop.end) {
      this.play(doc.loop.start); // fell behind (a background tab): restart
      return doc.loop.start;
    }
    const end = endOf(doc);
    if (pos >= end + 0.05 && !doc.loop.enabled) {
      this.stop();
      this.paused = end;
      this.onEnded?.();
    }
    return pos;
  }

  // --- meters -----------------------------------------------------------------------------------

  private static read(a: AnalyserNode, buf: Float32Array<ArrayBuffer>): Level {
    a.getFloatTimeDomainData(buf);
    let peak = 0;
    for (let i = 0; i < buf.length; i++) peak = Math.max(peak, Math.abs(buf[i]));
    return { peak, clip: peak >= 0.999 };
  }

  private scratch = new Float32Array(1024);

  levels(): { tracks: Map<string, Level>; master: Level } {
    const tracks = new Map<string, Level>();
    for (const [id, n] of this.tracks) tracks.set(id, Engine.read(n.meter, this.scratch));
    const master = Engine.read(this.masterMeter, this.scratch);
    // The clip light means "the mix goes over full scale" (the safety stage is bending it).
    return { tracks, master: { peak: master.peak, clip: Engine.read(this.overMeter, this.scratch).peak >= 1 } };
  }

  close(): void {
    this.stopSources();
    void this.ctx.close();
  }
}
