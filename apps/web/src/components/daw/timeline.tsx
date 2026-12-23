"use client";

import { useEffect, useRef, useState, type KeyboardEvent as RKeyboardEvent, type PointerEvent as RPointerEvent, type ReactNode, type RefObject } from "react";
import { barSeconds, beatSeconds, endOf, findClip, gridSeconds, moveClip, setClip, snapTime, trimEnd, trimStart, type Clip, type ProjectDoc, type Track } from "@/lib/daw/model";
import type { LoadState } from "@/lib/daw/loader";
import type { Peaks } from "@/lib/daw/peaks";
import { KIND_COLOR, REC, RULER_H, TRACK_H, clock } from "./theme";
import { WaveformCanvas } from "./waveform-canvas";

export type TimelineProps = {
  doc: ProjectDoc;
  pps: number; // pixels per second
  scrollX: number; // seconds at the left edge
  width: number; // the lanes' visible width in px
  selected: Set<string>;
  peaks: Map<string, Peaks>;
  /** Download state per asset (D-130): a clip whose audio isn't ready looks like it is loading. */
  loads?: ReadonlyMap<string, LoadState>;
  durations: Map<string, number>;
  playheadRef: RefObject<HTMLDivElement | null>;
  /** Apply an edit computed from the document as it was when the gesture began. */
  onEdit: (fn: (base: ProjectDoc) => ProjectDoc, group: string | null) => void;
  base: () => ProjectDoc;
  onGestureEnd: () => void;
  onSeek: (t: number, play: boolean) => void;
  /** The playhead now (the ruler moves it by keyboard from here). */
  position?: () => number;
  onSelect: (ids: string[], additive: boolean) => void;
  onContextMenu: (clipId: string, x: number, y: number) => void;
  onLoop: (start: number, end: number) => void;
  onScroll: (dxSeconds: number, zoomAt?: { factor: number; atSeconds: number }) => void;
  recording?: { trackId: string | null; start: number; length: number } | null;
};

type Mode = "move" | "left" | "right" | "fadein" | "fadeout";

/** The ruler: seconds always; bars and beats when the song has a tempo. Click to play from there,
 * drag to set a loop. */
function Ruler({ doc, pps, scrollX, width, onSeek, onLoop, onGestureEnd, onScroll, position }: Pick<TimelineProps, "doc" | "pps" | "scrollX" | "width" | "onSeek" | "onLoop" | "onGestureEnd" | "onScroll" | "position">) {
  const drag = useRef<{ x: number; t: number; moved: boolean } | null>(null);
  const [kbPos, setKbPos] = useState(0);
  // The last keyboard step: quick presses build on it, not on the playhead as last drawn (once a frame).
  const lastKey = useRef<{ t: number; at: number } | null>(null);
  const bar = barSeconds(doc);
  const beat = beatSeconds(doc);
  const ticks: ReactNode[] = [];
  const t0 = scrollX;
  const t1 = scrollX + width / pps;
  if (bar && beat) {
    const showBeats = beat * pps > 14;
    const everyBar = Math.max(1, Math.ceil(46 / (bar * pps)));
    for (let b = Math.max(0, Math.floor(t0 / bar)); b * bar <= t1; b++) {
      const x = (b * bar - t0) * pps;
      if (b % everyBar === 0)
        ticks.push(
          <div key={`b${b}`} className="absolute top-0 h-full border-l border-white/25" style={{ left: x }}>
            <span className="absolute top-1 left-1 tabular-nums text-micro text-n3">{b + 1}</span>
          </div>,
        );
      if (showBeats)
        for (let k = 1; k < doc.time_signature[0]; k++)
          ticks.push(<div key={`b${b}.${k}`} className="absolute bottom-0 h-2 border-l border-n5" style={{ left: x + k * beat * pps }} />);
    }
  } else {
    const step = [1, 2, 5, 10, 15, 30, 60, 120].find((s) => s * pps >= 60) ?? 300;
    for (let s = Math.max(0, Math.floor(t0 / step) * step); s <= t1; s += step) {
      ticks.push(
        <div key={s} className="absolute top-0 h-full border-l border-white/25" style={{ left: (s - t0) * pps }}>
          <span className="absolute top-1 left-1 text-micro text-n3">{clock(s, false)}</span>
        </div>,
      );
    }
  }
  const at = (clientX: number, el: HTMLElement) => Math.max(0, t0 + (clientX - el.getBoundingClientRect().left) / pps);
  return (
    <div
      role="slider"
      aria-label="Playhead: arrow keys move it (Shift: a bar), Home and End jump; click to play from there, drag to set a loop"
      aria-valuemin={0}
      aria-valuemax={Math.max(1, Math.round(endOf(doc)))}
      aria-valuenow={Math.round(kbPos)}
      aria-valuetext={clock(kbPos, false)}
      tabIndex={0}
      onFocus={() => setKbPos(position?.() ?? 0)}
      onKeyDown={(e) => {
        // Keyboard seeking (Phase 5 review B-1): a grid step (Shift: a bar), or 1 s / 5 s without
        // a tempo; Home/End; Page Up/Down move the view by a screen. The view follows.
        const recent = lastKey.current && performance.now() - lastKey.current.at < 600 ? lastKey.current.t : null;
        const now = recent ?? position?.() ?? kbPos;
        const step = e.shiftKey ? barSeconds(doc) || 5 : gridSeconds(doc) || 1;
        let to: number | null = null;
        if (e.key === "ArrowRight" || e.key === "ArrowUp") to = now + step;
        else if (e.key === "ArrowLeft" || e.key === "ArrowDown") to = now - step;
        else if (e.key === "Home") to = 0;
        else if (e.key === "End") to = endOf(doc);
        else if (e.key === "PageDown" || e.key === "PageUp") {
          e.preventDefault();
          onScroll((e.key === "PageDown" ? 1 : -1) * (t1 - t0) * 0.9);
          return;
        }
        if (to === null) return;
        e.preventDefault();
        to = Math.max(0, to);
        onSeek(to, false);
        setKbPos(to);
        lastKey.current = { t: to, at: performance.now() };
        if (to < t0 || to > t1) onScroll(to - t0 - (t1 - t0) / 2);
      }}
      data-testid="ruler"
      data-scroll-x
      className="relative cursor-pointer overflow-hidden border-b border-n6 bg-surface-2 select-none focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-white"
      style={{ height: RULER_H }}
      onPointerDown={(e) => {
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current = { x: e.clientX, t: at(e.clientX, e.currentTarget), moved: false };
      }}
      onPointerMove={(e) => {
        const d = drag.current;
        if (!d) return;
        if (Math.abs(e.clientX - d.x) > 4) d.moved = true;
        if (d.moved) onLoop(snapTime(doc, d.t), snapTime(doc, at(e.clientX, e.currentTarget)));
      }}
      onPointerUp={(e) => {
        const d = drag.current;
        drag.current = null;
        if (d && !d.moved) onSeek(at(e.clientX, e.currentTarget), true);
        if (d?.moved) onGestureEnd();
      }}
    >
      {ticks}
      {doc.loop.end > doc.loop.start && (
        <div
          className={`pointer-events-none absolute top-0 h-full border-x ${doc.loop.enabled ? "border-inst bg-inst/20" : "border-n5 bg-n7"}`}
          style={{ left: (doc.loop.start - t0) * pps, width: (doc.loop.end - doc.loop.start) * pps }}
        />
      )}
    </div>
  );
}

function ClipView({
  clip,
  track,
  props,
  laneTop,
  kbFocus,
  onKbMove,
}: {
  clip: Clip;
  track: Track;
  props: TimelineProps;
  laneTop: (clientY: number) => string | null;
  kbFocus: string | null;
  onKbMove: (clipId: string) => void;
}) {
  const el = useRef<HTMLDivElement>(null);
  // A clip moved by keyboard onto another lane is a new element: give it the focus back.
  useEffect(() => {
    if (kbFocus === clip.id && el.current && document.activeElement !== el.current) el.current.focus();
  });
  const { pps, scrollX, width, selected, peaks, loads } = props;
  const drag = useRef<{ mode: Mode; x: number; moved: boolean; group: string; clip: Clip } | null>(null);
  const left = (clip.start - scrollX) * pps;
  const w = clip.duration * pps;
  if (left > width || left + w < 0) return null;
  const color = KIND_COLOR[track.kind];
  const isSel = selected.has(clip.id);
  // Draw only the visible part of the clip's waveform.
  const visL = Math.max(0, -left);
  const visR = Math.min(w, width - left);
  const srcFrom = clip.offset + visL / pps;
  const srcTo = clip.offset + visR / pps;
  const version = clip.versions.find((v) => v.id === clip.active_version);
  const h = TRACK_H - 10;
  const load = loads?.get(version?.asset_id ?? clip.asset_id) ?? loads?.get(clip.asset_id);
  const ready = !load || load.status === "ready";
  const wave = peaks.get(version?.asset_id ?? clip.asset_id) ?? peaks.get(clip.asset_id);
  const pct = load && load.total ? Math.round((load.loaded / load.total) * 100) : 0;
  const loadLabel = !load || ready ? null : load.status === "error" ? "Couldn’t load" : load.status === "decoding" ? "Preparing…" : load.status === "waiting" ? "Waiting…" : `Loading ${pct}%`;

  /** Keyboard: arrows move (a grid step, or 0.1 s; Shift: a bar or 1 s), up/down change track,
   * Enter or the menu key opens the clip menu. S (split) and Delete work on the selection. */
  function key(e: RKeyboardEvent<HTMLDivElement>) {
    const d = props.doc;
    const step = (d.snap && gridSeconds(d)) || 0.1;
    const big = (d.snap && barSeconds(d)) || 1;
    const by = e.shiftKey ? big : step;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const delta = e.key === "ArrowLeft" ? -by : by;
      onKbMove(clip.id);
      // From the clip as it is in the document now: quick presses add up (from the clip as last
      // drawn, a press before the re-render was lost).
      props.onEdit((b) => {
        const cur = findClip(b, clip.id)?.clip.start ?? clip.start;
        return moveClip(b, clip.id, Math.max(0, cur + delta));
      }, null);
    } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      const i = d.tracks.findIndex((t) => t.id === track.id);
      const target = d.tracks[i + (e.key === "ArrowUp" ? -1 : 1)];
      if (!target) return;
      onKbMove(clip.id);
      props.onEdit((b) => moveClip(b, clip.id, clip.start, target.id), null);
    } else if (e.key === "Enter" || e.key === "ContextMenu") {
      e.preventDefault();
      const r = el.current?.getBoundingClientRect();
      props.onContextMenu(clip.id, (r?.left ?? 0) + 24, (r?.top ?? 0) + 24);
    }
  }

  function down(e: RPointerEvent<HTMLDivElement>, mode: Mode) {
    if (e.button !== 0) return;
    e.stopPropagation();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag.current = { mode, x: e.clientX, moved: false, group: `${mode}:${clip.id}:${e.timeStamp}`, clip };
    if (!isSel || e.shiftKey || e.ctrlKey || e.metaKey) props.onSelect([clip.id], e.shiftKey || e.ctrlKey || e.metaKey);
  }
  function move(e: RPointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d) return;
    const dx = (e.clientX - d.x) / pps;
    if (!d.moved && Math.abs(e.clientX - d.x) < 3) return;
    d.moved = true;
    const c = d.clip;
    const src = props.durations.get(c.asset_id) || c.offset + c.duration; // 0 = not known yet
    const snap = !e.altKey; // Alt: free, without the grid
    if (d.mode === "move") {
      const to = laneTop(e.clientY) ?? undefined;
      props.onEdit((b) => moveClip(b, c.id, snapTime(b, c.start + dx, b.snap && snap), to), d.group);
    } else if (d.mode === "left") props.onEdit((b) => trimStart(b, c.id, snapTime(b, c.start + dx, b.snap && snap)), d.group);
    else if (d.mode === "right") props.onEdit((b) => trimEnd(b, c.id, snapTime(b, c.start + c.duration + dx, b.snap && snap), src), d.group);
    else if (d.mode === "fadein") props.onEdit((b) => setClip(b, c.id, { fade_in: Math.max(0, c.fade_in + dx) }), d.group);
    else props.onEdit((b) => setClip(b, c.id, { fade_out: Math.max(0, c.fade_out - dx) }), d.group);
  }
  function up() {
    if (drag.current?.moved) props.onGestureEnd();
    drag.current = null;
  }

  return (
    <div
      ref={el}
      data-testid="clip"
      data-clip-id={clip.id}
      tabIndex={0}
      role="button"
      aria-roledescription="clip"
      onKeyDown={key}
      onFocus={() => {
        if (!isSel) props.onSelect([clip.id], false);
      }}
      aria-label={`${clip.name} on ${track.name}, ${clock(clip.start)} to ${clock(clip.start + clip.duration)}${loadLabel ? `, ${loadLabel}` : ""}`}
      aria-busy={!ready || undefined}
      data-loading={ready ? undefined : load?.status}
      className="absolute top-[5px] cursor-grab overflow-hidden rounded-[6px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white active:cursor-grabbing"
      style={{
        left,
        width: Math.max(w, 2),
        height: h,
        background: color.soft,
        boxShadow: isSel ? `inset 0 0 0 2px ${color.main}, 0 0 0 1px rgba(255,255,255,0.6)` : `inset 0 0 0 1px ${color.main}66`,
        opacity: track.mute ? 0.45 : 1,
      }}
      onPointerDown={(e) => down(e, "move")}
      onPointerMove={move}
      onPointerUp={up}
      onContextMenu={(e) => {
        e.preventDefault();
        if (!isSel) props.onSelect([clip.id], false);
        props.onContextMenu(clip.id, e.clientX, e.clientY);
      }}
    >
      <div className="absolute top-0 transition-opacity duration-300" style={{ left: visL, opacity: ready ? 1 : 0.35 }}>
        <WaveformCanvas peaks={wave} from={srcFrom} to={srcTo} width={Math.max(1, visR - visL)} height={h} color={color.wave} />
      </div>
      {!ready && !wave && (
        // No waveform yet either: a skeleton, so it never looks like an empty, finished clip.
        <div aria-hidden className="daw-skeleton pointer-events-none absolute inset-0" />
      )}
      {!ready && (
        <div aria-hidden className="pointer-events-none absolute bottom-0 left-0 h-1 bg-n6" style={{ left: visL, width: Math.max(1, visR - visL) }}>
          <div className={`h-full transition-[width] duration-200 ${load?.status === "error" ? "bg-alert" : "bg-white/70"}`} style={{ width: load?.status === "error" ? "100%" : `${load?.status === "decoding" ? 100 : pct}%` }} />
        </div>
      )}
      {/* fades: the ramps drawn as shaded triangles */}
      {clip.fade_in > 0 && (
        <svg aria-hidden className="pointer-events-none absolute top-0 left-0" width={clip.fade_in * pps} height={h} preserveAspectRatio="none" viewBox="0 0 10 10">
          <path d="M0 0 L10 0 L0 10 Z" fill="rgba(0,0,0,0.45)" />
        </svg>
      )}
      {clip.fade_out > 0 && (
        <svg aria-hidden className="pointer-events-none absolute top-0 right-0" width={clip.fade_out * pps} height={h} preserveAspectRatio="none" viewBox="0 0 10 10">
          <path d="M0 0 L10 0 L10 10 Z" fill="rgba(0,0,0,0.45)" />
        </svg>
      )}
      {/* The name stays at the visible left edge of the clip, on a dark chip so it reads on any waveform. */}
      <div className="pointer-events-none absolute top-1 flex items-center gap-1.5 truncate text-caption font-medium text-white" style={{ left: visL + 6, maxWidth: Math.max(0, visR - visL - 12) }}>
        <span className="truncate rounded bg-black/75 px-1">{clip.name}</span>
        {loadLabel && <span className="rounded bg-black/75 px-1 text-micro text-white/85">{loadLabel}</span>}
        {version && <span className="rounded bg-surface-0/40 px-1 text-micro text-white/80">{Math.round(clip.intensity * 100)}% processed</span>}
        {clip.gain_db !== 0 && <span className="rounded bg-surface-0/40 px-1 text-micro text-white/80">{clip.gain_db > 0 ? "+" : ""}{clip.gain_db.toFixed(1)} dB</span>}
      </div>
      {/* handles: trim at the edges, fades at the top corners */}
      <div data-testid="trim-left" className="absolute top-0 left-0 h-full w-2 cursor-ew-resize hover:bg-white/25" onPointerDown={(e) => down(e, "left")} onPointerMove={move} onPointerUp={up} />
      <div data-testid="trim-right" className="absolute top-0 right-0 h-full w-2 cursor-ew-resize hover:bg-white/25" onPointerDown={(e) => down(e, "right")} onPointerMove={move} onPointerUp={up} />
      <div title="Drag to fade in" className="absolute top-0 size-3 cursor-pointer rounded-sm bg-white/70 opacity-0 hover:opacity-100" style={{ left: Math.min(clip.fade_in * pps, w - 12) }} onPointerDown={(e) => down(e, "fadein")} onPointerMove={move} onPointerUp={up} />
      <div title="Drag to fade out" className="absolute top-0 size-3 cursor-pointer rounded-sm bg-white/70 opacity-0 hover:opacity-100" style={{ right: Math.min(clip.fade_out * pps, w - 12) }} onPointerDown={(e) => down(e, "fadeout")} onPointerMove={move} onPointerUp={up} />
    </div>
  );
}

export function Timeline(props: TimelineProps) {
  const { doc, pps, scrollX, width, playheadRef, recording } = props;
  const [kbFocus, setKbFocus] = useState<string | null>(null);
  const lanes = useRef<HTMLDivElement>(null);
  const laneAt = (clientY: number): string | null => {
    const el = lanes.current;
    if (!el) return null;
    const i = Math.floor((clientY - el.getBoundingClientRect().top) / TRACK_H);
    return doc.tracks[i]?.id ?? null;
  };
  const grid = beatSeconds(doc);
  const bar = barSeconds(doc);
  const gridLines: ReactNode[] = [];
  if (grid && bar && grid * pps > 10) {
    for (let t = Math.floor(scrollX / grid) * grid; t <= scrollX + width / pps; t += grid) {
      const isBar = Math.abs(t / bar - Math.round(t / bar)) < 1e-6;
      gridLines.push(<div key={t} className={`absolute top-0 h-full border-l ${isBar ? "border-n6" : "border-white/[0.04]"}`} style={{ left: (t - scrollX) * pps }} />);
    }
  }
  // The wheel (D-133): Ctrl/Cmd zooms the timeline (not the page); sideways (a trackpad, or Shift,
  // which Chrome turns into a sideways delta) scrolls time; plain up/down scrolls the tracks as
  // any page does. A non-passive listener, so the page's own zoom and scroll can be held back.
  const root = useRef<HTMLDivElement>(null);
  const wheel = useRef(props.onScroll);
  const view = useRef({ scrollX, pps });
  useEffect(() => {
    wheel.current = props.onScroll;
    view.current = { scrollX, pps };
  });
  useEffect(() => {
    const el = root.current;
    if (!el) return;
    const on = (e: WheelEvent) => {
      const { scrollX: sx, pps: p } = view.current;
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        const rect = el.getBoundingClientRect();
        wheel.current(0, { factor: e.deltaY < 0 ? 1.15 : 1 / 1.15, atSeconds: sx + (e.clientX - rect.left) / p });
        return;
      }
      const dx = e.deltaX || (e.shiftKey ? e.deltaY : 0);
      if (dx !== 0 && Math.abs(dx) >= Math.abs(e.shiftKey ? 0 : e.deltaY)) {
        e.preventDefault();
        wheel.current(dx / p);
      }
    };
    el.addEventListener("wheel", on, { passive: false });
    return () => el.removeEventListener("wheel", on);
  }, []);
  return (
    <div ref={root} className="relative min-w-0 flex-1 select-none">
      <Ruler doc={doc} pps={pps} scrollX={scrollX} width={width} onSeek={props.onSeek} onLoop={props.onLoop} onGestureEnd={props.onGestureEnd} onScroll={props.onScroll} position={props.position} />
      <div
        ref={lanes}
        className="relative overflow-hidden"
        style={{ height: doc.tracks.length * TRACK_H }}
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          props.onSelect([], false);
          const rect = e.currentTarget.getBoundingClientRect();
          props.onSeek(scrollX + (e.clientX - rect.left) / pps, false);
        }}
      >
        <div aria-hidden className="pointer-events-none absolute inset-0">
          {gridLines}
        </div>
        {doc.tracks.map((t, i) => (
          <div key={t.id} data-testid="lane" className="absolute right-0 left-0 border-b border-n7" style={{ top: i * TRACK_H, height: TRACK_H }}>
            {t.clips.map((c) => (
              <ClipView key={c.id} clip={c} track={t} props={props} laneTop={laneAt} kbFocus={kbFocus} onKbMove={setKbFocus} />
            ))}
            {recording && recording.trackId === t.id && (
              <div className="absolute top-[5px] rounded-[6px] border-2 bg-rec/20" style={{ borderColor: REC, left: (recording.start - scrollX) * pps, width: recording.length * pps, height: TRACK_H - 10 }} />
            )}
          </div>
        ))}
        {recording && recording.trackId === null && (
          <div
            data-testid="recording-ghost"
            className="absolute rounded-[6px] border-2 bg-rec/20"
            style={{ borderColor: REC, top: doc.tracks.length * TRACK_H - TRACK_H + 5, left: (recording.start - scrollX) * pps, width: Math.max(2, recording.length * pps), height: TRACK_H - 10 }}
          />
        )}
      </div>
      <div ref={playheadRef} data-testid="playhead" aria-hidden className="pointer-events-none absolute top-0 bottom-0 z-10 w-px bg-vocal" style={{ left: 0, transform: "translateX(-9999px)" }}>
        <div className="absolute -top-0 -left-[6px] h-3 w-[13px] rounded-b-sm bg-vocal" />
      </div>
    </div>
  );
}
