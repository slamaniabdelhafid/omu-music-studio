"use client";

import { DotsThreeVertical, Guitar, Metronome, Microphone, MicrophoneStage, MusicNotes, PianoKeys, WaveSine, Waveform } from "@phosphor-icons/react";
import { useState } from "react";
import type { Track } from "@/lib/daw/model";
import { ContextMenu } from "./context-menu";
import { KIND_COLOR, KIND_LABEL, TRACK_H } from "./theme";

const ICON = { vocal: Microphone, ai_vocal: MicrophoneStage, instrumental: Guitar, mix: Waveform, other: MusicNotes };

/** A track's icon; an instrumental stem's by what it holds (audit V-23): drums, bass, the rest. */
function TrackIcon({ track }: { track: Track }) {
  const props = { "aria-hidden": true, size: 24, weight: "duotone" } as const;
  const n = track.name.toLowerCase();
  if (track.kind === "instrumental") {
    if (n.includes("drum") || n.includes("beat")) return <Metronome {...props} />;
    if (n.includes("bass")) return <WaveSine {...props} />;
    if (n.includes("other") || n.includes("key") || n.includes("piano")) return <PianoKeys {...props} />;
    return <Guitar {...props} />;
  }
  const Icon = ICON[track.kind];
  return <Icon {...props} />;
}

export type TrackHeaderProps = {
  track: Track;
  /** Phones (D-184): name, mute and solo only; volume and pan are in the mixer. */
  compact?: boolean;
  index: number;
  count: number;
  selected: boolean;
  onSelect: () => void;
  onChange: (patch: Partial<Pick<Track, "name" | "volume_db" | "pan" | "mute" | "solo">>, group: string | null) => void;
  onGestureEnd: () => void;
  onMove: (delta: number) => void;
  onDelete: () => void;
  onEffects: () => void;
  meterRef: (el: HTMLDivElement | null) => void;
};

export function TrackHeader({ meterRef, ...p }: TrackHeaderProps) {
  const { track } = p;
  const [renaming, setRenaming] = useState(false);
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const color = KIND_COLOR[track.kind];
  return (
    <div
      data-testid="track-header"
      className={`relative flex border-b border-n7 ${p.selected ? "bg-n7" : "bg-surface-2"}`}
      style={{ height: TRACK_H }}
      onPointerDown={p.onSelect}
    >
      <div className="w-1 shrink-0" style={{ background: color.main }} />
      <div className={`${p.compact ? "hidden" : "flex"} w-11 shrink-0 items-center justify-center`} style={{ color: color.main }} title={track.source_note || KIND_LABEL[track.kind]}>
        <TrackIcon track={track} />
      </div>
      <div className={`flex min-w-0 flex-1 flex-col justify-center gap-1.5 py-2 pr-2 ${p.compact ? "pl-2" : ""}`}>
        <div className="flex items-center gap-1">
          {renaming ? (
            <input
              autoFocus
              aria-label="Track name"
              defaultValue={track.name}
              maxLength={60}
              className="h-7 min-w-0 flex-1 rounded-md border border-n4 bg-surface-0/40 px-1.5 text-ui text-n1"
              onBlur={(e) => {
                p.onChange({ name: e.currentTarget.value }, null);
                setRenaming(false);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") e.currentTarget.blur();
                if (e.key === "Escape") setRenaming(false);
              }}
            />
          ) : (
            <button type="button" className="-my-0.5 min-w-0 flex-1 truncate py-0.5 text-left text-ui font-semibold text-n1" title={`${track.name}: double-click to rename`} onDoubleClick={() => setRenaming(true)}>
              {/* A track name may be Arabic: it keeps its own direction inside the row (D-185). */}
              <bdi>{track.name}</bdi>
            </button>
          )}
          <button
            type="button"
            aria-label={`${track.name} menu`}
            title="Track menu"
            aria-haspopup="menu"
            aria-expanded={!!menu}
            className="grid size-7 place-items-center rounded-md text-n3 hover:bg-n6 hover:text-n1"
            onClick={(e) => {
              const r = e.currentTarget.getBoundingClientRect();
              setMenu((m) => (m ? null : { x: r.right - 240, y: r.bottom + 4 }));
            }}
          >
            <DotsThreeVertical aria-hidden size={16} weight="bold" />
          </button>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            aria-pressed={track.mute}
            aria-label={`Mute ${track.name}`}
            title={track.mute ? "Unmute" : "Mute"}
            className={`h-7 w-7 shrink-0 rounded-md border text-caption font-bold transition-colors duration-(--duration-fast) ${track.mute ? "border-warn bg-warn text-black" : "border-n5 text-n2 hover:bg-n6"}`}
            onClick={() => p.onChange({ mute: !track.mute }, null)}
          >
            M
          </button>
          <button
            type="button"
            aria-pressed={track.solo}
            aria-label={`Solo ${track.name}`}
            title={track.solo ? "Stop soloing" : "Solo: hear only this"}
            className={`h-7 w-7 shrink-0 rounded-md border text-caption font-bold transition-colors duration-(--duration-fast) ${track.solo ? "text-black" : "text-n2 hover:bg-n6"}`}
            style={track.solo ? { background: color.main, borderColor: color.main } : { borderColor: `${color.main}88` }}
            onClick={() => p.onChange({ solo: !track.solo }, null)}
          >
            S
          </button>
          {!p.compact && (<>
          <input
            type="range"
            aria-label={`${track.name} volume`}
            aria-valuetext={track.volume_db <= -60 ? "silent" : `${track.volume_db > 0 ? "+" : ""}${track.volume_db.toFixed(1)} dB`}
            min={-40}
            max={6}
            step={0.5}
            value={Math.max(-40, track.volume_db)}
            onChange={(e) => p.onChange({ volume_db: Number(e.currentTarget.value) <= -40 ? -60 : Number(e.currentTarget.value) }, `vol:${track.id}`)}
            onPointerUp={p.onGestureEnd}
            onKeyUp={p.onGestureEnd}
            className="daw-range min-w-0 flex-1"
            style={{ ["--daw-accent" as string]: color.main }}
            title={`${track.volume_db <= -60 ? "-∞" : track.volume_db.toFixed(1)} dB`}
          />
          {/* The volume in dB, readable without hovering (D-184). */}
          <span aria-hidden className="num w-9 shrink-0 text-right text-caption text-n2">{track.volume_db <= -60 ? "-∞" : track.volume_db.toFixed(1)}</span>
          <input
            type="range"
            aria-label={`${track.name} pan`}
            aria-valuetext={track.pan === 0 ? "centre" : `${Math.round(Math.abs(track.pan) * 100)} percent ${track.pan < 0 ? "left" : "right"}`}
            min={-1}
            max={1}
            step={0.05}
            value={track.pan}
            onChange={(e) => p.onChange({ pan: Number(e.currentTarget.value) }, `pan:${track.id}`)}
            onDoubleClick={() => p.onChange({ pan: 0 }, null)}
            onPointerUp={p.onGestureEnd}
            className="daw-range w-9"
            style={{ ["--daw-accent" as string]: "var(--color-n3)" }}
            title={track.pan === 0 ? "Pan: centre" : `Pan: ${Math.round(Math.abs(track.pan) * 100)} ${track.pan < 0 ? "L" : "R"}`}
          />
          </>)}
        </div>
        <div aria-hidden className="h-1 overflow-hidden rounded-full bg-n6">
          <div ref={meterRef} className="h-full w-0 rounded-full" style={{ background: color.main }} />
        </div>
      </div>
      {menu && (
        <ContextMenu
          x={menu.x}
          y={menu.y}
          label={`${track.name} track`}
          onClose={() => setMenu(null)}
          items={[
            { label: "Rename", onSelect: () => setRenaming(true) },
            { label: "Effects…", onSelect: p.onEffects },
            { label: "Move up", onSelect: () => p.onMove(-1), disabled: p.index === 0 },
            { label: "Move down", onSelect: () => p.onMove(1), disabled: p.index === p.count - 1 },
            { label: "sep", onSelect: () => {}, separator: true },
            { label: "Delete track", onSelect: p.onDelete, danger: true },
          ]}
        />
      )}
    </div>
  );
}
