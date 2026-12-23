/**
 * The OMU Studio project document (D-118), as the browser edits it. It mirrors the server's schema
 * (apps/api/src/omu/studio/model.py, version 1): the server validates every save with the same
 * rules, and its render plays the same document. Every edit here is a pure function that returns a
 * new document, so undo/redo is a stack of documents and tests need no browser.
 *
 * Non-destructive: clips point at audio by asset id with a source offset and a length; the audio
 * files themselves are never changed. Times in seconds, volumes in dB, pan -1..+1.
 */

export type TrackKind = "mix" | "instrumental" | "ai_vocal" | "vocal" | "other";
export type EffectType = "eq" | "compressor" | "reverb" | "delay" | "chorus" | "gate" | "deesser" | "limiter";
export type Operation = "clean" | "enhance" | "ai_mix" | "ai_master";

export type Effect = { id: string; type: EffectType; enabled: boolean; params: Record<string, number> };
export type ProcessedVersion = { id: string; asset_id: string; operation: Operation; label: string; summary: string };
export type Clip = {
  id: string;
  asset_id: string;
  name: string;
  start: number;
  offset: number;
  duration: number;
  gain_db: number;
  fade_in: number;
  fade_out: number;
  versions: ProcessedVersion[];
  active_version: string | null;
  intensity: number;
  take: number | null;
};
export type Track = {
  id: string;
  name: string;
  kind: TrackKind;
  volume_db: number;
  pan: number;
  mute: boolean;
  solo: boolean;
  effects: Effect[];
  clips: Clip[];
  source_note: string;
};
export type ProjectDoc = {
  schema_version: 1;
  title: string;
  sample_rate: 44100 | 48000;
  bpm: number | null;
  time_signature: [number, number];
  key: string | null;
  snap: boolean;
  grid: "1/1" | "1/2" | "1/4" | "1/8" | "1/16";
  latency_ms: number;
  master: { volume_db: number; limiter: boolean; ceiling_db: number };
  loop: { enabled: boolean; start: number; end: number };
  tracks: Track[];
  meta: Record<string, unknown>;
};

export const MIN_CLIP = 0.02;
export const MAX_SECONDS = 20 * 60;
export const MAX_TRACKS = 32; // as the server (model.py)

export function uid(): string {
  return Math.random().toString(16).slice(2, 10) + Date.now().toString(16).slice(-4);
}

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);
const round = (v: number) => Math.round(v * 1e6) / 1e6;

/** A document as loaded from the API, with defaults filled in (older or partial documents). */
export function normalize(raw: unknown): ProjectDoc {
  const d = raw as Partial<ProjectDoc>;
  return {
    schema_version: 1,
    title: d.title ?? "Untitled",
    sample_rate: d.sample_rate ?? 44100,
    bpm: d.bpm ?? null,
    time_signature: (d.time_signature as [number, number]) ?? [4, 4],
    key: d.key ?? null,
    snap: d.snap ?? true,
    grid: d.grid ?? "1/4",
    latency_ms: d.latency_ms ?? 0,
    master: { volume_db: 0, limiter: true, ceiling_db: -1, ...d.master },
    loop: { enabled: false, start: 0, end: 0, ...d.loop },
    tracks: (d.tracks ?? []).map((t) => ({
      ...t,
      effects: t.effects ?? [],
      source_note: t.source_note ?? "",
      clips: ((t.clips ?? []) as Partial<Clip>[]).map((c) => ({
        gain_db: 0,
        fade_in: 0,
        fade_out: 0,
        offset: 0,
        versions: [],
        active_version: null,
        intensity: 1,
        take: null,
        name: "Clip",
        ...c,
      })) as Clip[],
    })),
    meta: d.meta ?? {},
  };
}

// --- reading ------------------------------------------------------------------------------------

export function endOf(doc: ProjectDoc): number {
  let end = 0;
  for (const t of doc.tracks) for (const c of t.clips) end = Math.max(end, c.start + c.duration);
  return end;
}

export function findClip(doc: ProjectDoc, clipId: string): { track: Track; clip: Clip } | null {
  for (const track of doc.tracks) {
    const clip = track.clips.find((c) => c.id === clipId);
    if (clip) return { track, clip };
  }
  return null;
}

/** Mute always silences; when any track is soloed only soloed tracks play (as the server render). */
export function audibleTrackIds(doc: ProjectDoc): Set<string> {
  const soloed = doc.tracks.some((t) => t.solo);
  return new Set(doc.tracks.filter((t) => !t.mute && (t.solo || !soloed)).map((t) => t.id));
}

// --- the musical grid ---------------------------------------------------------------------------

/** Seconds per beat (the time signature's denominator note) at the project's tempo. */
export function beatSeconds(doc: Pick<ProjectDoc, "bpm" | "time_signature">): number | null {
  if (!doc.bpm) return null;
  return (60 / doc.bpm) * (4 / doc.time_signature[1]);
}

export function barSeconds(doc: Pick<ProjectDoc, "bpm" | "time_signature">): number | null {
  const beat = beatSeconds(doc);
  return beat === null ? null : beat * doc.time_signature[0];
}

/** The grid step in seconds ("1/4" = a quarter note), or null without a tempo. */
export function gridSeconds(doc: Pick<ProjectDoc, "bpm" | "grid">): number | null {
  if (!doc.bpm) return null;
  const [, den] = doc.grid.split("/").map(Number);
  return (240 / doc.bpm) / den; // a whole note is 4 quarter notes of 60/bpm s
}

export function snapTime(doc: ProjectDoc, t: number, enabled = doc.snap): number {
  const step = gridSeconds(doc);
  if (!enabled || !step) return Math.max(0, t);
  return Math.max(0, Math.round(t / step) * step);
}

// --- small helpers -------------------------------------------------------------------------------

function mapTracks(doc: ProjectDoc, fn: (t: Track) => Track): ProjectDoc {
  return { ...doc, tracks: doc.tracks.map(fn) };
}

function mapClip(doc: ProjectDoc, clipId: string, fn: (c: Clip) => Clip): ProjectDoc {
  return mapTracks(doc, (t) => (t.clips.some((c) => c.id === clipId) ? { ...t, clips: t.clips.map((c) => (c.id === clipId ? fn(c) : c)) } : t));
}

function fitFades(c: Clip): Clip {
  const total = c.fade_in + c.fade_out;
  if (total <= c.duration) return c;
  const s = c.duration / total;
  return { ...c, fade_in: c.fade_in * s, fade_out: c.fade_out * s };
}

// --- clip edits ----------------------------------------------------------------------------------

/** Move a clip to a new start, and optionally onto another track. */
export function moveClip(doc: ProjectDoc, clipId: string, start: number, toTrackId?: string): ProjectDoc {
  const found = findClip(doc, clipId);
  if (!found) return doc;
  const moved = { ...found.clip, start: round(clamp(start, 0, MAX_SECONDS - found.clip.duration)) };
  const target = toTrackId && doc.tracks.some((t) => t.id === toTrackId) ? toTrackId : found.track.id;
  return mapTracks(doc, (t) => {
    let clips = t.clips.filter((c) => c.id !== clipId);
    if (t.id === target) clips = [...clips, moved].sort((a, b) => a.start - b.start);
    return clips === t.clips ? t : { ...t, clips };
  });
}

/**
 * Trim a clip's start (the left edge): the audio under the clip stays where it is on the timeline,
 * so the start and the source offset move together. `sourceDuration` bounds how far it can grow.
 */
export function trimStart(doc: ProjectDoc, clipId: string, newStart: number): ProjectDoc {
  return mapClip(doc, clipId, (c) => {
    const end = c.start + c.duration;
    const earliest = c.start - c.offset; // can't reveal audio before the source begins
    const start = clamp(newStart, Math.max(0, earliest), end - MIN_CLIP);
    const shift = start - c.start;
    return fitFades({ ...c, start: round(start), offset: round(c.offset + shift), duration: round(end - start) });
  });
}

/** Trim a clip's end (the right edge), bounded by the source's length. */
export function trimEnd(doc: ProjectDoc, clipId: string, newEnd: number, sourceDuration: number): ProjectDoc {
  return mapClip(doc, clipId, (c) => {
    // An unknown source length (0) never shortens the clip below what it already shows.
    const known = sourceDuration > 0 ? sourceDuration : c.offset + c.duration;
    const latest = c.start + (known - c.offset);
    const end = clamp(newEnd, c.start + MIN_CLIP, latest);
    return fitFades({ ...c, duration: round(end - c.start) });
  });
}

/** Split a clip at time `t` (on the timeline) into two clips that play exactly as before. */
export function splitClip(doc: ProjectDoc, clipId: string, t: number): ProjectDoc {
  const found = findClip(doc, clipId);
  if (!found) return doc;
  const c = found.clip;
  if (t <= c.start + MIN_CLIP || t >= c.start + c.duration - MIN_CLIP) return doc;
  const left: Clip = { ...c, duration: round(t - c.start), fade_out: 0 };
  const right: Clip = { ...c, id: uid(), start: round(t), offset: round(c.offset + (t - c.start)), duration: round(c.start + c.duration - t), fade_in: 0 };
  return mapTracks(doc, (tr) => (tr.id === found.track.id ? { ...tr, clips: tr.clips.flatMap((x) => (x.id === clipId ? [fitFades(left), fitFades(right)] : [x])) } : tr));
}

/** Split every given clip that the playhead crosses. */
export function splitAt(doc: ProjectDoc, clipIds: string[], t: number): ProjectDoc {
  return clipIds.reduce((d, id) => splitClip(d, id, t), doc);
}

export function deleteClips(doc: ProjectDoc, clipIds: string[]): ProjectDoc {
  const ids = new Set(clipIds);
  return mapTracks(doc, (t) => (t.clips.some((c) => ids.has(c.id)) ? { ...t, clips: t.clips.filter((c) => !ids.has(c.id)) } : t));
}

/** A copy right after the original, on the same track. Returns the new document and the new id. */
export function duplicateClip(doc: ProjectDoc, clipId: string): [ProjectDoc, string | null] {
  const found = findClip(doc, clipId);
  if (!found) return [doc, null];
  const copy = { ...found.clip, id: uid(), take: null, start: round(found.clip.start + found.clip.duration) };
  if (copy.start + copy.duration > MAX_SECONDS) return [doc, null];
  return [mapTracks(doc, (t) => (t.id === found.track.id ? { ...t, clips: [...t.clips, copy] } : t)), copy.id];
}

export type ClipboardItem = { trackId: string; clip: Clip };

export function copyClips(doc: ProjectDoc, clipIds: string[]): ClipboardItem[] {
  return clipIds.flatMap((id) => {
    const f = findClip(doc, id);
    return f ? [{ trackId: f.track.id, clip: f.clip }] : [];
  });
}

/** Paste at `at`: the earliest clip lands there, the others keep their spacing; each goes back to
 * its own track, or to `fallbackTrackId` if that track is gone. */
export function pasteClips(doc: ProjectDoc, items: ClipboardItem[], at: number, fallbackTrackId: string | null): [ProjectDoc, string[]] {
  if (!items.length) return [doc, []];
  const first = Math.min(...items.map((i) => i.clip.start));
  const ids: string[] = [];
  let out = doc;
  for (const { trackId, clip } of items) {
    const target = out.tracks.some((t) => t.id === trackId) ? trackId : fallbackTrackId;
    if (!target) continue;
    const copy = { ...clip, id: uid(), take: null, start: round(clamp(at + (clip.start - first), 0, MAX_SECONDS - clip.duration)) };
    ids.push(copy.id);
    out = mapTracks(out, (t) => (t.id === target ? { ...t, clips: [...t.clips, copy] } : t));
  }
  return [out, ids];
}

export function setClip(doc: ProjectDoc, clipId: string, patch: Partial<Pick<Clip, "name" | "gain_db" | "fade_in" | "fade_out" | "active_version" | "intensity">>): ProjectDoc {
  return mapClip(doc, clipId, (c) => {
    const next = { ...c, ...patch };
    next.gain_db = clamp(next.gain_db, -60, 12);
    next.fade_in = clamp(next.fade_in, 0, next.duration);
    next.fade_out = clamp(next.fade_out, 0, next.duration);
    next.intensity = clamp(next.intensity, 0, 1);
    next.name = next.name.slice(0, 80);
    return fitFades(next);
  });
}

export function addVersion(doc: ProjectDoc, clipId: string, version: ProcessedVersion): ProjectDoc {
  return mapClip(doc, clipId, (c) => ({ ...c, versions: [...c.versions, version].slice(-20), active_version: version.id, intensity: 1 }));
}

// --- track edits ---------------------------------------------------------------------------------

export function newTrack(name: string, kind: TrackKind = "vocal"): Track {
  return { id: uid(), name, kind, volume_db: 0, pan: 0, mute: false, solo: false, effects: [], clips: [], source_note: "" };
}

export function addTrack(doc: ProjectDoc, track: Track, afterId?: string): ProjectDoc {
  if (doc.tracks.length >= MAX_TRACKS) return doc;
  const i = afterId ? doc.tracks.findIndex((t) => t.id === afterId) : -1;
  const tracks = [...doc.tracks];
  tracks.splice(i < 0 ? tracks.length : i + 1, 0, track);
  return { ...doc, tracks };
}

export function deleteTrack(doc: ProjectDoc, trackId: string): ProjectDoc {
  return { ...doc, tracks: doc.tracks.filter((t) => t.id !== trackId) };
}

export function moveTrack(doc: ProjectDoc, trackId: string, delta: number): ProjectDoc {
  const i = doc.tracks.findIndex((t) => t.id === trackId);
  const j = i + delta;
  if (i < 0 || j < 0 || j >= doc.tracks.length) return doc;
  const tracks = [...doc.tracks];
  const [t] = tracks.splice(i, 1);
  tracks.splice(j, 0, t);
  return { ...doc, tracks };
}

export function setTrack(doc: ProjectDoc, trackId: string, patch: Partial<Pick<Track, "name" | "volume_db" | "pan" | "mute" | "solo">>): ProjectDoc {
  return mapTracks(doc, (t) => {
    if (t.id !== trackId) return t;
    const next = { ...t, ...patch };
    next.volume_db = clamp(next.volume_db, -60, 6);
    next.pan = clamp(next.pan, -1, 1);
    const name = (patch.name ?? t.name).trim().slice(0, 60);
    next.name = name || t.name;
    return next;
  });
}

export function setEffects(doc: ProjectDoc, trackId: string, effects: Effect[]): ProjectDoc {
  return mapTracks(doc, (t) => (t.id === trackId ? { ...t, effects: effects.slice(0, 12) } : t));
}

export function setMaster(doc: ProjectDoc, patch: Partial<ProjectDoc["master"]>): ProjectDoc {
  const m = { ...doc.master, ...patch };
  return { ...doc, master: { ...m, volume_db: clamp(m.volume_db, -60, 6), ceiling_db: clamp(m.ceiling_db, -12, 0) } };
}

export function setLoop(doc: ProjectDoc, loop: Partial<ProjectDoc["loop"]>): ProjectDoc {
  const l = { ...doc.loop, ...loop };
  const start = clamp(Math.min(l.start, l.end), 0, MAX_SECONDS);
  const end = clamp(Math.max(l.start, l.end), 0, MAX_SECONDS);
  return { ...doc, loop: { enabled: l.enabled && end - start > 0.05, start: round(start), end: round(end) } };
}

/** A recorded take: a clip on its own new track ("Take N"), placed where the recording began
 * (already corrected for latency by the caller). */
export function addTake(doc: ProjectDoc, assetId: string, start: number, duration: number, afterTrackId?: string): [ProjectDoc, string, string] {
  const n = Math.max(0, ...doc.tracks.flatMap((t) => t.clips.map((c) => c.take ?? 0))) + 1;
  const clip: Clip = {
    id: uid(),
    asset_id: assetId,
    name: `Take ${n}`,
    // A take that begins before 0 (latency compensation at the very start) loses that part.
    start: round(Math.max(0, start)),
    offset: round(Math.max(0, -start)),
    duration: round(Math.max(MIN_CLIP, duration - Math.max(0, -start))),
    gain_db: 0,
    fade_in: 0,
    fade_out: 0,
    versions: [],
    active_version: null,
    intensity: 1,
    take: n,
  };
  if (doc.tracks.length >= MAX_TRACKS) {
    // No room for another track: the take goes onto the last vocal track instead.
    const host = [...doc.tracks].reverse().find((t) => t.kind === "vocal") ?? doc.tracks[doc.tracks.length - 1];
    return [mapTracks(doc, (t) => (t.id === host.id ? { ...t, clips: [...t.clips, clip] } : t)), host.id, clip.id];
  }
  const track = { ...newTrack(`Take ${n}`, "vocal"), clips: [clip] };
  return [addTrack(doc, track, afterTrackId), track.id, clip.id];
}

/** Takes are the clips recorded in the Studio, newest last. */
export function takes(doc: ProjectDoc): { track: Track; clip: Clip }[] {
  return doc.tracks
    .flatMap((track) => track.clips.filter((c) => c.take !== null).map((clip) => ({ track, clip })))
    .sort((a, b) => (a.clip.take ?? 0) - (b.clip.take ?? 0));
}
