"use client";

import {
  ArrowArcLeft,
  ArrowArcRight,
  ArrowLeft,
  DownloadSimple,
  FloppyDisk,
  GearSix,
  MagnifyingGlassMinus,
  MagnifyingGlassPlus,
  BookOpen,
  Question,
  Pause,
  Play,
  Record,
  Repeat,
  SkipBack,
  SpeakerHigh,
  Stop,
} from "@phosphor-icons/react";
import Link from "next/link";
import type { RefObject } from "react";
import { Button } from "@/components/ui/button";
import { clock } from "./theme";

/** The OMU Studio guide, served by the web app (docs/studio/OMU-Studio-Guide.pdf). */
export const GUIDE_URL = "/guide/OMU-Studio-Guide.pdf";

export type SaveState = "saved" | "dirty" | "saving" | "error" | "conflict";

export type ToolbarProps = {
  title: string;
  backHref: string;
  playing: boolean;
  recording: boolean;
  recordSeconds: number;
  looping: boolean;
  timeRef: RefObject<HTMLSpanElement | null>;
  duration: number;
  bpm: number | null;
  timeSignature: [number, number];
  masterDb: number;
  canUndo: boolean;
  canRedo: boolean;
  save: SaveState;
  onPlay: () => void;
  onStop: () => void;
  onRewind: () => void;
  onRecord: () => void;
  onLoop: () => void;
  onMaster: (db: number) => void;
  onMasterEnd: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onZoom: (factor: number) => void;
  onSave: () => void;
  onSettings: () => void;
  onExport: () => void;
  onHelp: () => void;
};

const SAVE_TEXT: Record<SaveState, string> = { saved: "Saved", dirty: "Unsaved changes", saving: "Saving…", error: "Not saved: retrying", conflict: "Changed in another tab" };

/** A toolbar button: an icon with a name (screen readers) and a tooltip (the same words). */
function ToolButton({ label, onClick, disabled, active, children, testId, className = "" }: { label: string; onClick: () => void; disabled?: boolean; active?: boolean; children: React.ReactNode; testId?: string; className?: string }) {
  return (
    <Button variant="tool" size="icon" aria-label={label} title={label} data-testid={testId} disabled={disabled} aria-pressed={active} onClick={onClick} className={`${active ? "text-inst aria-pressed:text-inst" : "text-n1"} ${className}`}>
      {children}
    </Button>
  );
}

export function Toolbar({ timeRef, ...p }: ToolbarProps) {
  return (
    <header className="flex h-[60px] shrink-0 items-center gap-2 border-b border-n6 bg-surface-2 px-3 max-sm:px-2 xl:gap-3">
      <Link href={p.backHref} aria-label="Back to the song" title="Back to the song" className="grid size-9 place-items-center rounded-md text-n2 transition-colors duration-(--duration-fast) hover:bg-n6 hover:text-n1">
        <ArrowLeft aria-hidden size={18} />
      </Link>
      <div className="mr-1 min-w-[6rem] max-w-64 flex-1 overflow-hidden" data-testid="song-title">
        {/* The song's name in its own direction, cut at its own end; Arabic letters in Plex (D-185). */}
        <p dir="auto" className="song-name truncate text-ui font-semibold text-n1" title={p.title}>
          {p.title}
        </p>
        <p data-testid="save-state" className={`flex items-center gap-1 text-caption ${p.save === "conflict" || p.save === "error" ? "text-alert" : "text-n3"}`}>
          {p.save !== "saved" && <span aria-hidden className={`size-1.5 rounded-full ${p.save === "saving" ? "bg-inst" : p.save === "dirty" ? "bg-warn" : "bg-alert"}`} />}
          {SAVE_TEXT[p.save]}
        </p>
      </div>

      {/* Transport and clock: in the bar on wide screens, a bottom dock with a big Record
          below 1100 px (D-184). One element, moved by CSS, so each control exists once. */}
      <div
        data-testid="transport"
        className="flex shrink-0 items-center gap-2 max-[1100px]:fixed max-[1100px]:inset-x-0 max-[1100px]:bottom-0 max-[1100px]:z-30 max-[1100px]:h-[76px] max-[1100px]:justify-center max-[1100px]:gap-3 max-[1100px]:border-t max-[1100px]:border-n6 max-[1100px]:bg-surface-2 max-[1100px]:px-3"
      >
      <div className="flex shrink-0 items-center gap-0.5 rounded-md border border-n6 bg-surface-1 p-1 max-[1100px]:gap-1 max-[1100px]:border-0 max-[1100px]:bg-transparent">
        <ToolButton label="Back to start" onClick={p.onRewind} className="max-sm:size-8">
          <SkipBack aria-hidden size={18} weight="fill" />
        </ToolButton>
        <ToolButton label={p.playing ? "Pause (Space)" : "Play (Space)"} onClick={p.onPlay} testId="play">
          {p.playing ? <Pause aria-hidden size={20} weight="fill" /> : <Play aria-hidden size={20} weight="fill" className="text-inst" />}
        </ToolButton>
        <ToolButton label="Stop" onClick={p.onStop} testId="stop">
          <Stop aria-hidden size={18} weight="fill" />
        </ToolButton>
        {/* Red is the recording colour: the dot always, the whole button while recording. */}
        <Button
          variant="tool"
          size="icon"
          aria-label={p.recording ? "Stop recording" : "Record vocals"}
          title={p.recording ? "Stop recording" : "Record vocals"}
          data-testid="record"
          aria-pressed={p.recording}
          onClick={p.onRecord}
          className={`max-[1100px]:size-14 max-[1100px]:rounded-full max-[1100px]:[&_svg]:size-7 ${p.recording ? "bg-rec-strong hover:bg-rec-strong aria-pressed:bg-rec-strong max-[1100px]:ring-4 max-[1100px]:ring-rec/30" : "max-[1100px]:bg-rec-strong max-[1100px]:hover:bg-rec-strong/85"}`}
        >
          {p.recording ? <Stop aria-hidden size={20} weight="fill" className="text-white" /> : <Record aria-hidden size={20} weight="fill" className="text-rec max-[1100px]:text-white" />}
        </Button>
        <ToolButton label="Loop the selected section" onClick={p.onLoop} active={p.looping} testId="loop">
          <Repeat aria-hidden size={18} weight="bold" />
        </ToolButton>
      </div>

      {/* On a phone the REC timer takes the clock's place while recording (no room for both). */}
      <div className={`flex min-w-[7rem] shrink-0 flex-col items-center rounded-md border border-n6 bg-surface-1 px-2 py-1 xl:min-w-[8.5rem] xl:px-3 max-[1100px]:border-0 max-[1100px]:bg-transparent max-sm:min-w-0 max-sm:px-0 ${p.recording ? "max-sm:hidden" : ""}`}>
        <span ref={timeRef} data-testid="position" className="num text-lg leading-tight font-semibold text-n1">
          00:00.000
        </span>
        <span className="num text-micro text-n3">of {clock(p.duration)}</span>
      </div>
      {p.recording && (
        <span data-testid="record-timer" className="num flex items-center gap-1.5 rounded-md bg-rec-strong px-2 py-1 text-ui font-semibold text-white">
          <span aria-hidden className="size-2 rounded-full bg-white motion-safe:animate-pulse" /> REC {clock(p.recordSeconds, false)}
        </span>
      )}
      </div>

      {/* Tempo and metre: below 1536 px they give way to zoom (the ruler and Settings show them). */}
      <div className="hidden items-center gap-4 rounded-md border border-n6 bg-surface-1 px-3 py-1 text-center 2xl:flex">
        <div>
          <p className="num text-base leading-tight font-semibold text-n1">{p.bpm ? Math.round(p.bpm) : "–"}</p>
          <p className="text-micro text-n3">BPM</p>
        </div>
        <div>
          <p className="num text-base leading-tight font-semibold text-n1">{p.timeSignature.join("/")}</p>
          <p className="text-micro text-n3">Time</p>
        </div>
      </div>

      <label className="hidden items-center gap-2 text-n2 xl:ml-auto xl:flex" title={`Master volume: ${p.masterDb.toFixed(1)} dB`}>
        <SpeakerHigh aria-hidden size={18} />
        <input
          type="range"
          aria-label="Master volume"
          min={-40}
          max={6}
          step={0.5}
          value={Math.max(-40, p.masterDb)}
          onChange={(e) => p.onMaster(Number(e.currentTarget.value))}
          onPointerUp={p.onMasterEnd}
          className="daw-range w-16 xl:w-28"
          style={{ ["--daw-accent" as string]: "var(--color-inst)" }}
        />
      </label>

      <div className="ml-auto flex items-center gap-0.5 xl:ml-0">
        <ToolButton label="Undo (Ctrl+Z)" onClick={p.onUndo} disabled={!p.canUndo} testId="undo">
          <ArrowArcLeft aria-hidden size={18} />
        </ToolButton>
        <ToolButton label="Redo (Ctrl+Y)" onClick={p.onRedo} disabled={!p.canRedo} testId="redo">
          <ArrowArcRight aria-hidden size={18} />
        </ToolButton>
        {/* Zoom, Save and Help give way below 1280 px (Ctrl+wheel zooms, saving is automatic,
            ? opens the shortcuts); the master volume is in the mixer too. */}
        <span className="hidden items-center gap-0.5 xl:flex">
          <ToolButton label="Zoom out" onClick={() => p.onZoom(1 / 1.5)}>
            <MagnifyingGlassMinus aria-hidden size={18} />
          </ToolButton>
          <ToolButton label="Zoom in" onClick={() => p.onZoom(1.5)}>
            <MagnifyingGlassPlus aria-hidden size={18} />
          </ToolButton>
        </span>
        <span className="hidden items-center gap-0.5 xl:flex">
          <ToolButton label="Save (Ctrl+S)" onClick={p.onSave} testId="save">
            <FloppyDisk aria-hidden size={18} />
          </ToolButton>
          <ToolButton label="Keyboard shortcuts (?)" onClick={p.onHelp} testId="help">
            <Question aria-hidden size={18} />
          </ToolButton>
          {/* The full guide (a PDF the app serves from public/guide). */}
          <a href={GUIDE_URL} target="_blank" rel="noopener" aria-label="User guide (opens the PDF)" title="User guide (opens the PDF)" data-testid="guide" className="hidden size-9 place-items-center rounded-md 2xl:grid text-n1 transition-colors duration-(--duration-fast) hover:bg-n6">
            <BookOpen aria-hidden size={18} />
          </a>
        </span>
        <ToolButton label="Settings" onClick={p.onSettings} testId="settings">
          <GearSix aria-hidden size={18} />
        </ToolButton>
      </div>
      {/* The one primary action here: white, as everywhere in OMU. */}
      <Button variant="primary" size="sm" data-testid="export" onClick={p.onExport} aria-label="Export" className="rounded-md max-sm:px-2.5">
        <DownloadSimple aria-hidden weight="bold" /> <span className="max-sm:hidden">Export</span>
      </Button>
    </header>
  );
}
