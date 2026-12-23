"use client";

import { ArrowArcLeft, ArrowArcRight, ArrowLeft, Pause, Play, Stop } from "@phosphor-icons/react";
import Link from "next/link";
import type { Ref } from "react";
import { clock } from "@/components/song/audio-player";
import { Button } from "@/components/ui/button";

export type TransportBarProps = {
  title: string;
  backHref: string;
  playing: boolean;
  /** False when the version has no audio: play and stop are disabled with that reason. */
  canPlay: boolean;
  onPlayPause: () => void;
  onStop: () => void;
  /** The time readout is written by the audio clock through this ref, not by React (studio-ui-plan §5). */
  timeRef: Ref<HTMLSpanElement>;
  duration: number;
  bpm: number | null;
  musicalKey: string | null;
  timeSignature: string | null;
  canUndo: boolean;
  canRedo: boolean;
  /** An undo, redo or chat request is in flight. */
  pending: boolean;
  onUndo: () => void;
  onRedo: () => void;
};

/**
 * The Studio's top bar: back to the song, transport, the plan's tempo and key, time, undo/redo.
 * Snapshots, the metronome and the master meter come in later steps (studio-ui-plan §7).
 */
export function TransportBar({
  title,
  backHref,
  playing,
  canPlay,
  onPlayPause,
  onStop,
  timeRef,
  duration,
  bpm,
  musicalKey,
  timeSignature,
  canUndo,
  canRedo,
  pending,
  onUndo,
  onRedo,
}: TransportBarProps) {
  return (
    <header className="flex h-14 shrink-0 items-center gap-4 border-b border-n6 px-4 max-lg:h-auto max-lg:flex-wrap max-lg:gap-x-3 max-lg:gap-y-2 max-lg:py-2">
      <Link href={backHref} className="flex min-w-0 items-center gap-1.5 text-ui text-n2 hover:text-n1 max-lg:basis-full">
        <ArrowLeft aria-hidden className="size-4 shrink-0" />
        <span dir="auto" className="song-name truncate">{title}</span>
      </Link>

      <div role="group" aria-label="Transport" className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={onPlayPause}
          disabled={!canPlay}
          aria-label={playing ? "Pause" : "Play"}
          title={canPlay ? "Play or pause (Space)" : "This version has no audio to play"}
          className="grid size-9 place-items-center rounded-full bg-white text-black transition-[transform,background-color] duration-150 ease-[var(--ease-out)] hover:bg-white/85 active:scale-[0.97] disabled:bg-n7 disabled:text-n3 [&_svg]:size-4"
        >
          {playing ? <Pause aria-hidden weight="fill" /> : <Play aria-hidden weight="fill" className="translate-x-px" />}
        </button>
        <Button variant="ghost" size="icon" onClick={onStop} disabled={!canPlay} aria-label="Stop" title="Stop and go to the start">
          <Stop aria-hidden weight="fill" />
        </Button>
      </div>

      <p className="tabular flex items-baseline gap-1 text-ui text-n1">
        <span ref={timeRef} aria-label="Position">
          {clock(0)}
        </span>
        <span className="text-n3">/ {clock(duration)}</span>
      </p>

      <dl className="tabular flex items-baseline gap-3 text-caption text-n3">
        {bpm != null && (
          <div className="flex gap-1">
            <dt className="sr-only">Tempo</dt>
            <dd>{bpm} BPM</dd>
          </div>
        )}
        {timeSignature && (
          <div className="flex gap-1">
            <dt className="sr-only">Time signature</dt>
            <dd>{timeSignature}</dd>
          </div>
        )}
        {musicalKey && (
          <div className="flex gap-1">
            <dt className="sr-only">Key</dt>
            <dd>{musicalKey}</dd>
          </div>
        )}
      </dl>

      <div role="group" aria-label="Edit history" className="ml-auto flex items-center gap-1">
        <Button variant="ghost" size="sm" onClick={onUndo} disabled={!canUndo || pending} title="Undo (Ctrl+Z)">
          <ArrowArcLeft aria-hidden />
          Undo
        </Button>
        <Button variant="ghost" size="sm" onClick={onRedo} disabled={!canRedo || pending} title="Redo (Ctrl+Shift+Z)">
          <ArrowArcRight aria-hidden />
          Redo
        </Button>
      </div>
    </header>
  );
}
