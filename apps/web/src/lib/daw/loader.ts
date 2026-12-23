/**
 * The Studio's audio loading (D-130). Waveforms first, sound next, nothing twice:
 *
 * 1. Peaks: every file's waveform peaks (a few KB of JSON from the server) are fetched at once,
 *    so every clip draws its real waveform within a second or two.
 * 2. Audio: files download one at a time, in the order given (the tracks you hear first, the
 *    Original mix before anything muted), as the light preview (Ogg Vorbis); if a browser can't
 *    decode it, the full-quality original is used instead. Each file reports its progress.
 * 3. Cache: every download is kept in the browser's Cache Storage under the asset's id (an
 *    asset never changes), so reopening the Studio downloads nothing. If the cache isn't
 *    available (a private window, no space), loading simply works without it.
 *
 * The full-quality originals are still what export and processing use, on the server.
 */
import type { Peaks } from "./peaks";

export type LoadState = { status: "waiting" | "loading" | "decoding" | "ready" | "error"; loaded: number; total: number; error?: string };

export type LoadItem = { id: string; url: string; preview_url?: string | null; peaks_url?: string | null };

const CACHE = "omu-studio-audio-v1";
const cacheKey = (id: string, kind: string) => `https://omu.local/studio/${id}/${kind}`;

async function openCache(): Promise<Cache | null> {
  try {
    return typeof caches === "undefined" ? null : await caches.open(CACHE);
  } catch {
    return null;
  }
}

/** Fetch with download progress; served from (and saved to) the cache when it can be. */
export async function fetchCached(id: string, kind: string, url: string, onProgress?: (loaded: number, total: number) => void, signal?: AbortSignal): Promise<ArrayBuffer> {
  const cache = await openCache();
  try {
    const hit = await cache?.match(cacheKey(id, kind));
    if (hit) {
      const data = await hit.arrayBuffer();
      onProgress?.(data.byteLength, data.byteLength);
      return data;
    }
  } catch {
    /* a broken cache entry: download it again */
  }
  // A tunnel blip or a busy server (network error, 5xx) is tried again twice, after 1.5 s and
  // 4 s; a 4xx (a bad or expired link) is not (D-136).
  let r: Response | null = null;
  for (let attempt = 0; ; attempt++) {
    try {
      r = await fetch(url, { signal });
      if (r.ok || r.status < 500 || attempt >= 2) break;
    } catch (err) {
      if (signal?.aborted || attempt >= 2) throw err;
    }
    await new Promise((res) => setTimeout(res, attempt === 0 ? 1500 : 4000));
  }
  if (!r.ok) throw new Error(`download failed (${r.status})`);
  const total = Number(r.headers.get("content-length")) || 0;
  let data: ArrayBuffer;
  if (r.body && onProgress) {
    const reader = r.body.getReader();
    const parts: Uint8Array[] = [];
    let loaded = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parts.push(value);
      loaded += value.byteLength;
      onProgress(loaded, total || loaded);
    }
    const out = new Uint8Array(loaded);
    let at = 0;
    for (const p of parts) {
      out.set(p, at);
      at += p.byteLength;
    }
    data = out.buffer;
  } else data = await r.arrayBuffer();
  try {
    await cache?.put(cacheKey(id, kind), new Response(data.slice(0), { headers: { "content-type": r.headers.get("content-type") ?? "application/octet-stream" } }));
  } catch {
    /* no room or no cache: fine, it plays anyway */
  }
  return data;
}

type PeaksJson = { rate: number; block: number; frames: number; peaks: string };

export function decodePeaks(p: PeaksJson): Peaks & { frames: number } {
  const bin = atob(p.peaks);
  const data = new Float32Array(bin.length);
  for (let i = 0; i < bin.length; i++) data[i] = bin.charCodeAt(i) / 255;
  return { data, rate: p.rate, block: p.block, frames: p.frames };
}

export async function loadPeaks(item: LoadItem, signal?: AbortSignal): Promise<(Peaks & { frames: number }) | null> {
  if (!item.peaks_url) return null;
  try {
    const data = await fetchCached(item.id, "peaks", item.peaks_url, undefined, signal);
    return decodePeaks(JSON.parse(new TextDecoder().decode(data)) as PeaksJson);
  } catch {
    return null; // the waveform comes from the decoded audio instead
  }
}

/**
 * Download and decode each item in order, one at a time. `decode` turns bytes into a buffer
 * (the engine's AudioContext). Items added later join the queue; the same id is never loaded twice.
 */
export class AudioQueue<B> {
  private states = new Map<string, LoadState>();
  private queue: LoadItem[] = [];
  private active: AbortController | null = null; // the controller of the loop that is running
  private listeners = new Set<() => void>();
  private snapshot: ReadonlyMap<string, LoadState> = new Map();
  private abort = new AbortController();

  constructor(
    private decode: (data: ArrayBuffer) => Promise<B>,
    private onReady: (id: string, buf: B) => void,
  ) {}

  subscribe = (fn: () => void): (() => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };

  getSnapshot = (): ReadonlyMap<string, LoadState> => this.snapshot;

  private set(id: string, s: LoadState): void {
    this.states.set(id, s);
    this.snapshot = new Map(this.states);
    this.listeners.forEach((f) => f());
  }

  /** Mark an id ready without downloading (a fresh recording made in this browser). */
  done(id: string): void {
    this.set(id, { status: "ready", loaded: 1, total: 1 });
  }

  add(items: LoadItem[]): void {
    for (const it of items) {
      if (this.states.has(it.id)) continue;
      this.set(it.id, { status: "waiting", loaded: 0, total: 0 });
      this.queue.push(it);
    }
    void this.run();
  }

  /** Try a failed item again. */
  retry(item: LoadItem): void {
    if (this.states.get(item.id)?.status !== "error") return;
    this.states.delete(item.id);
    this.add([item]);
  }

  /** Start (again) after close(): React's development mode unmounts and mounts once more. */
  open(): void {
    if (this.abort.signal.aborted) this.abort = new AbortController();
  }

  /** Stop: the download in flight is cancelled, and whatever isn't ready loads again after open(). */
  close(): void {
    this.abort.abort();
    this.queue = [];
    for (const [id, st] of this.states) if (st.status !== "ready") this.states.delete(id);
    this.snapshot = new Map(this.states);
    this.listeners.forEach((f) => f());
  }

  private async run(): Promise<void> {
    const ctrl = this.abort;
    if (this.active === ctrl || ctrl.signal.aborted) return;
    this.active = ctrl;
    try {
      // The abort is checked before taking the next item: a loop stopped by close() must not take
      // one from the queue a reopened loader filled again (it would stay "waiting" for ever).
      for (;;) {
        if (ctrl.signal.aborted) return;
        const item = this.queue.shift();
        if (!item) break;
        const progress = (loaded: number, total: number) => this.set(item.id, { status: "loading", loaded, total });
        progress(0, 0);
        try {
          let buf: B | null = null;
          if (item.preview_url) {
            try {
              // fetchCached already retried a blip twice: a failure here is lasting (the server
              // couldn't build the preview), so the original is used, as before previews existed.
              const data = await fetchCached(item.id, "preview", item.preview_url, progress, ctrl.signal);
              this.set(item.id, { status: "decoding", loaded: data.byteLength, total: data.byteLength });
              buf = await this.decode(data);
            } catch (err) {
              if (ctrl.signal.aborted) throw err;
              buf = null; // no preview, or one this browser can't decode: the original, below
            }
          }
          if (buf === null) {
            const data = await fetchCached(item.id, "original", item.url, progress, ctrl.signal);
            this.set(item.id, { status: "decoding", loaded: data.byteLength, total: data.byteLength });
            buf = await this.decode(data);
          }
          if (ctrl.signal.aborted) return;
          this.onReady(item.id, buf);
          this.set(item.id, { status: "ready", loaded: 1, total: 1 });
        } catch (err) {
          if (ctrl.signal.aborted) return;
          this.set(item.id, { status: "error", loaded: 0, total: 0, error: err instanceof Error ? err.message : "couldn’t load" });
        }
      }
    } finally {
      if (this.active === ctrl) this.active = null;
    }
  }
}
