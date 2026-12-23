/**
 * An in-memory stand-in for OMU's API, answering the Studio's calls at the network layer. It keeps
 * the project between page loads (so "reopen and find it unchanged" is a real reload), checks
 * revisions like the server, stores uploaded recordings, and finishes jobs at once. Audio is
 * generated here: known tones, so waveforms and playback have real samples.
 */
import type { Page, Route } from "@playwright/test";

export const API = "http://127.0.0.1:8999";
const SONG = "11111111-1111-4111-8111-111111111111";
const PROJECT = "22222222-2222-4222-8222-222222222222";
export const SONG_ID = SONG;

function wav(seconds: number, freq: number, level = 0.4, rate = 44100): Buffer {
  const n = Math.floor(seconds * rate);
  const buf = Buffer.alloc(44 + n * 2);
  buf.write("RIFF", 0);
  buf.writeUInt32LE(36 + n * 2, 4);
  buf.write("WAVE", 8);
  buf.write("fmt ", 12);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(rate, 24);
  buf.writeUInt32LE(rate * 2, 28);
  buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34);
  buf.write("data", 36);
  buf.writeUInt32LE(n * 2, 40);
  for (let i = 0; i < n; i++) {
    // a tone that swells and fades every 2 s, so the waveform has a visible shape
    const env = 0.3 + 0.7 * Math.abs(Math.sin((Math.PI * i) / (rate * 2)));
    buf.writeInt16LE(Math.round(Math.sin((2 * Math.PI * freq * i) / rate) * level * env * 32767), 44 + i * 2);
  }
  return buf;
}

/** Waveform peaks as the server makes them (studio/preview.py): the max of each 512 frames. */
function peaksJson(wavData: Buffer): unknown {
  const rate = wavData.readUInt32LE(24);
  const n = (wavData.length - 44) / 2;
  const out: number[] = [];
  for (let b = 0; b * 512 < n; b++) {
    let m = 0;
    for (let i = b * 512; i < Math.min(n, (b + 1) * 512); i++) m = Math.max(m, Math.abs(wavData.readInt16LE(44 + i * 2)) / 32768);
    out.push(Math.ceil(m * 255));
  }
  return { rate, block: 512, frames: n, peaks: Buffer.from(out).toString("base64") };
}

type Asset = { id: string; url: string; preview_url?: string; peaks_url?: string; kind: string; duration_s: number; stem_name: string | null; separator: string | null; label: string };

export class FakeApi {
  audio = new Map<string, Buffer>();
  assets = new Map<string, Asset>();
  revision = 1;
  saves: unknown[] = [];
  uploads: Buffer[] = [];
  jobs: { kind: string; params: Record<string, unknown> }[] = [];
  doc: Record<string, unknown>;

  /** `extraTracks`: more instrumental tracks, each with its own 24 s clip (the perf tests). */
  peaks = new Map<string, unknown>();
  peaksServed = 0;
  previewsServed = 0;
  mockStems: boolean;

  constructor(opts: { extraTracks?: number; mockStems?: boolean } = {}) {
    this.mockStems = opts.mockStems ?? false;
    const mk = (id: string, label: string, kind: string, freq: number, stem: string | null, secs = 24) => {
      this.audio.set(id, wav(secs, freq));
      this.assets.set(id, { id, url: `${API}/files/${id}.wav`, preview_url: `${API}/files/${id}.wav.preview.ogg`, peaks_url: `${API}/files/${id}.wav.peaks.json`, kind, duration_s: secs, stem_name: stem, separator: stem ? (this.mockStems ? "mock" : "demucs") : null, label });
      this.peaks.set(id, peaksJson(this.audio.get(id)!));
    };
    mk("a0000000-0000-4000-8000-000000000001", "Vocals stem", "stem", 440, "vocals");
    mk("a0000000-0000-4000-8000-000000000002", "Drums stem", "stem", 110, "drums");
    mk("a0000000-0000-4000-8000-000000000003", "Original mix", "master", 220, null);
    const clip = (id: string, asset: string, name: string) => ({ id, asset_id: asset, name, start: 0, offset: 0, duration: 24, gain_db: 0, fade_in: 0, fade_out: 0, versions: [], active_version: null, intensity: 1, take: null });
    const track = (id: string, name: string, kind: string, clips: unknown[], mute = false) => ({ id, name, kind, volume_db: 0, pan: 0, mute, solo: false, effects: [], clips, source_note: "" });
    this.doc = {
      schema_version: 1,
      title: "Night Drive",
      sample_rate: 44100,
      bpm: 120,
      time_signature: [4, 4],
      key: "A minor",
      snap: true,
      grid: "1/4",
      latency_ms: 0,
      master: { volume_db: 0, limiter: true, ceiling_db: -1 },
      loop: { enabled: false, start: 0, end: 0 },
      tracks: [
        track("tv", "AI Vocals", "ai_vocal", [clip("cv", "a0000000-0000-4000-8000-000000000001", "AI Vocals")]),
        track("td", "Drums", "instrumental", [clip("cd", "a0000000-0000-4000-8000-000000000002", "Drums")]),
        track("tm", "Original mix", "mix", [clip("cm", "a0000000-0000-4000-8000-000000000003", "Original mix")], true),
        track("tu", "My Vocals", "vocal", []),
        ...Array.from({ length: opts.extraTracks ?? 0 }, (_, i) => {
          const id = `c0000000-0000-4000-8000-${String(i + 1).padStart(12, "0")}`;
          mk(id, `Extra ${i + 1}`, "stem", 165 + i * 30, "other");
          return track(`tx${i}`, `Extra ${i + 1}`, "instrumental", [clip(`cx${i}`, id, `Extra ${i + 1}`)]);
        }),
      ],
      meta: {},
    };
    if (this.mockStems) {
      // As the server opens a song whose stems are mock (D-129): the Original mix plays alone.
      const tracks = (this.doc.tracks as { kind: string; mute: boolean }[]).filter((t) => t.kind === "mix" || t.kind === "vocal");
      tracks.forEach((t) => (t.mute = false));
      this.doc.tracks = tracks;
      this.doc.meta = { stems: "mock", mock_stems_hidden: true };
    }
  }

  project() {
    return {
      id: PROJECT,
      song_id: SONG,
      source_version_id: null,
      current_version_id: null,
      revision: this.revision,
      data: this.doc,
      assets: Object.fromEntries(this.assets),
      stems: this.mockStems ? "mock" : "real",
      stems_note: this.mockStems ? "This song has no real stems yet, so the Studio plays the Original mix as one track. Real stems need a GPU session." : "Separated from the song when it was made (Demucs).",
      separation_available: false,
    };
  }

  async install(page: Page): Promise<void> {
    await page.route(`${API}/**`, (route) => this.handle(route));
  }

  private json(route: Route, body: unknown, status = 200) {
    return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body), headers: { "access-control-allow-origin": "*" } });
  }

  private async handle(route: Route) {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    if (req.method() === "OPTIONS") return route.fulfill({ status: 204, headers: { "access-control-allow-origin": "*", "access-control-allow-methods": "*", "access-control-allow-headers": "*" } });
    if (path.endsWith(".peaks.json")) {
      this.peaksServed++;
      const body = this.peaks.get(path.slice(7).replace(/\.wav\.peaks\.json$/, ""));
      return body ? this.json(route, body) : route.fulfill({ status: 404 });
    }
    if (path.endsWith(".preview.ogg")) this.previewsServed++;
    if (path.startsWith("/files/")) {
      const id = path.slice(7).replace(/\.wav(\.preview\.ogg)?$/, "");
      const data = this.audio.get(id);
      return data ? route.fulfill({ status: 200, body: data, contentType: "audio/wav", headers: { "access-control-allow-origin": "*" } }) : route.fulfill({ status: 404 });
    }
    if (path === `/v1/songs/${SONG}/studio`) return this.json(route, this.project());
    if (path === `/v1/studio/${PROJECT}` && req.method() === "PUT") {
      const body = req.postDataJSON() as { revision: number; data: Record<string, unknown> };
      if (body.revision !== this.revision) return this.json(route, { detail: "the project changed since you loaded it" }, 409);
      this.doc = body.data;
      this.revision += 1;
      this.saves.push(body.data);
      return this.json(route, this.project());
    }
    if (path === `/v1/studio/${PROJECT}/recordings`) {
      const data = req.postDataBuffer() ?? Buffer.alloc(0);
      this.uploads.push(data);
      const id = `b0000000-0000-4000-8000-${String(this.uploads.length).padStart(12, "0")}`;
      this.audio.set(id, data);
      const rate = data.readUInt32LE(24);
      const frames = data.readUInt32LE(40) / (data.readUInt16LE(34) / 8) / data.readUInt16LE(22);
      const asset = { id, url: `${API}/files/${id}.wav`, kind: "voice_take", duration_s: frames / rate, stem_name: null, separator: null, label: "Recording" };
      this.assets.set(id, asset);
      return this.json(route, asset, 201);
    }
    if (path === `/v1/studio/${PROJECT}/jobs`) {
      const body = req.postDataJSON() as { kind: string; params: Record<string, unknown> };
      this.jobs.push(body);
      if (body.kind === "export") {
        const id = "e0000000-0000-4000-8000-000000000001";
        this.audio.set(id, wav(2, 330));
        const asset = { id, url: `${API}/files/${id}.wav`, kind: "studio_export", duration_s: 24, stem_name: null, separator: null, label: "Full mix (WAV)" };
        return this.json(route, { id: "j1", project_id: PROJECT, kind: "export", status: "done", params: body.params, result: { mix_asset_id: id, format: "wav" }, error: null, assets: { [id]: asset } }, 202);
      }
      if (body.kind === "process") {
        const id = "f0000000-0000-4000-8000-000000000001";
        this.audio.set(id, wav(24, 440, 0.7));
        const op = String(body.params.operation);
        const label = { clean: "Clean vocals (DSP)", enhance: "Enhance vocals (DSP)", ai_mix: "AI Mix (DSP, rule-based)", ai_master: "AI Master (DSP)" }[op] ?? op;
        const asset = { id, url: `${API}/files/${id}.wav`, kind: "studio_processed", duration_s: 24, stem_name: null, separator: null, label };
        this.assets.set(id, asset);
        return this.json(route, { id: "j2", project_id: PROJECT, kind: "process", status: "done", params: body.params, result: { asset_id: id, label, summary: "Compressor 3:1 at -20 dB; presence +2 dB at 4 kHz." }, error: null, assets: { [id]: asset } }, 202);
      }
      return this.json(route, { detail: "needs a GPU session" }, 409);
    }
    return this.json(route, { detail: `not faked: ${req.method()} ${path}` }, 404);
  }
}
