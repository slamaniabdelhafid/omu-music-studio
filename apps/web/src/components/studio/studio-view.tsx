"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { clock } from "@/components/song/audio-player";
import { usePlayer } from "@/components/player/player-provider";
import { ChatDock, type ChatDockProps, type Exchange } from "@/components/studio/chat-dock";
import { SnapshotsPanel, type SnapshotsPanelProps } from "@/components/studio/snapshots-panel";
import { VoiceLane } from "@/components/studio/voice-lane";
import { LazyWaveform } from "@/components/studio/lazy-waveform";
import { TrackList } from "@/components/studio/track-list";
import { TransportBar } from "@/components/studio/transport-bar";
import type { WaveformControls } from "@/components/studio/waveform";
import type { Schemas } from "@/lib/api/client";
import { effectRegions, mockPeaks, needsResync, sectionMarks, takeTime, trackLabel } from "@/lib/studio";

export type StudioViewProps = {
  song: Schemas["SongOut"];
  version: Schemas["VersionDetailOut"] | undefined;
  edits: Schemas["EditsOut"] | undefined;
  /** A version is being made: new-audio changes wait for it. */
  busy: boolean;
  exchanges: Exchange[];
  onSend: ChatDockProps["onSend"];
  onConfirm: ChatDockProps["onConfirm"];
  confirmBlockedBecause: string | null;
  onUndo: () => void;
  onRedo: () => void;
  stepPending: boolean;
  snapshots: Omit<SnapshotsPanelProps, "versionNumber">;
  /** Voice takes on the current version (D-094); absent where the page doesn't load them. */
  voice?: {
    takes: Schemas["VoiceTakeOut"][] | undefined;
    onUpload: (file: File) => Promise<unknown>;
    onDelete?: (takeId: string) => Promise<unknown>;
  };
};

/** Only the whole mix until separation runs on the GPU (studio-ui-plan §1, D-082). */
const TRACKS = ["mix"];

/**
 * The Studio, step 1 (studio-ui-plan §7 steps 3 and 4): transport, a timeline with the plan's
 * sections, the Mix lane's waveform with effect regions, lane headers, and the chat dock wired
 * to the edit engine. Desktop only.
 */
export function StudioView(p: StudioViewProps) {
  const { song, version, edits } = p;
  const player = usePlayer();
  const current = song.versions.find((v) => v.id === song.current_version_id) ?? song.versions.at(-1);
  const plan = version?.plan ?? null;
  const planned = plan?.sections.reduce((sum, s) => sum + s.duration_s, 0) ?? 0;
  const duration = current?.duration_s || planned;
  const url = current?.master_url ?? null;

  const peaks = useMemo(() => mockPeaks(current?.id ?? song.id, duration || 1, plan?.sections ?? []), [current?.id, song.id, duration, plan]);
  const marks = useMemo(() => sectionMarks(plan?.sections ?? [], duration), [plan, duration]);
  const regions = useMemo(() => effectRegions(edits), [edits]);

  // A chosen voice take plays along with the mix (D-099): its own <audio>, started, paused and
  // seeked with the mix, shifted by the take's measured offset, re-aligned when it drifts.
  const [takeId, setTakeId] = useState<string | null>(null);
  const [takeVolume, setTakeVolume] = useState(0.8);
  const takeAudio = useRef<HTMLAudioElement>(null);
  const mixTime = useRef(0);
  const take = p.voice?.takes?.find((t) => t.id === takeId && t.audio_url);
  const takeOffset = (take?.check.offset_ms as number | null | undefined) ?? 0;

  const controls = useRef<WaveformControls | null>(null);
  const timeRef = useRef<HTMLSpanElement>(null);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    if (takeAudio.current) takeAudio.current.volume = takeVolume;
  }, [takeVolume, take?.id]);
  useEffect(() => {
    const a = takeAudio.current;
    if (!a) return;
    if (playing) {
      a.currentTime = takeTime(mixTime.current, takeOffset);
      void a.play().catch(() => {});
    } else a.pause();
  }, [playing, take?.id, takeOffset]);

  // One thing plays at a time: the app-wide player stops when the Studio opens.
  const pauseShared = useRef(player.playing && player.track ? () => player.toggle(player.track!) : null);
  useEffect(() => {
    pauseShared.current?.();
  }, []);

  // Keyboard: Space plays or pauses; Ctrl+Z undoes and Ctrl+Shift+Z (or Ctrl+Y) redoes. Never
  // while typing, and keyboard actions don't animate (emil-design-eng).
  const keys = useRef({ undo: p.onUndo, redo: p.onRedo, canUndo: false, canRedo: false });
  useEffect(() => {
    keys.current = { undo: p.onUndo, redo: p.onRedo, canUndo: !!edits?.can_undo && !p.stepPending, canRedo: !!edits?.can_redo && !p.stepPending };
  });
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const el = e.target instanceof Element ? e.target : null;
      if (el?.closest("input, textarea, select, [contenteditable]")) return;
      const mod = e.ctrlKey || e.metaKey;
      if (e.key === " " && !mod) {
        if (el?.closest("button, a, [role=button]")) return;
        e.preventDefault();
        controls.current?.playPause();
      } else if (mod && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) {
          if (keys.current.canRedo) keys.current.redo();
        } else if (keys.current.canUndo) keys.current.undo();
      } else if (mod && e.key.toLowerCase() === "y") {
        e.preventDefault();
        if (keys.current.canRedo) keys.current.redo();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const songHref = `/songs/${song.id}`;
  const nextVersion = (song.versions.at(-1)?.version_number ?? 0) + 1;

  return (
    <>
      {/* Chat edits (D-186): below 1024 px the three columns stack and the page scrolls,
          instead of the old "needs a wider window" notice. */}
      <div className="flex h-full min-h-0 flex-col max-lg:h-auto">
        <h1 className="sr-only">Chat edits: {song.title}</h1>
        <TransportBar
          title={song.title}
          backHref={songHref}
          playing={playing}
          canPlay={!!url && duration > 0}
          onPlayPause={() => controls.current?.playPause()}
          onStop={() => {
            controls.current?.stop();
            if (timeRef.current) timeRef.current.textContent = clock(0);
          }}
          timeRef={timeRef}
          duration={duration}
          bpm={plan?.bpm ?? null}
          musicalKey={plan?.key ?? null}
          timeSignature={plan?.time_signature ?? null}
          canUndo={!!edits?.can_undo}
          canRedo={!!edits?.can_redo}
          pending={p.stepPending}
          onUndo={p.onUndo}
          onRedo={p.onRedo}
        />

        <div className="grid min-h-0 flex-1 grid-cols-[220px_minmax(0,1fr)_minmax(320px,380px)] max-lg:grid-cols-1">
          <div className="flex flex-col border-r border-n6">
            <div aria-hidden className="h-[46px] border-b border-n6" />
            <TrackList tracks={TRACKS} effective={edits?.effective} />
            <p className="px-4 pt-4 pb-4 text-caption text-n3">More lanes (vocals, drums, bass) appear once stems are separated on the GPU.</p>
            {current && (
              <div className="min-h-0 overflow-y-auto">
                <SnapshotsPanel {...p.snapshots} versionNumber={current.version_number} />
              </div>
            )}
          </div>

          <section aria-label="Timeline" className="flex min-w-0 flex-col overflow-x-hidden">
            <ol aria-label="Sections" className="relative h-7 border-b border-n6">
              {marks.map((m, i) => (
                <li
                  key={i}
                  className="absolute top-0 flex h-full items-center truncate border-l border-n5 px-1.5 text-caption text-n2"
                  style={{ left: `${(m.start / duration) * 100}%`, width: `${((m.end - m.start) / duration) * 100}%` }}
                  title={`${m.name}, ${clock(m.start)}–${clock(m.end)}`}
                >
                  {m.name}
                </li>
              ))}
            </ol>
            {duration > 0 ? (
              <div className="border-b border-n6">
                <LazyWaveform
                  url={url}
                  peaks={peaks}
                  duration={duration}
                  regions={regions}
                  label={`${trackLabel("mix")} waveform, ${clock(duration)}`}
                  onReady={(c) => (controls.current = c)}
                  onPlayingChange={setPlaying}
                  onTime={(t) => {
                    if (timeRef.current) timeRef.current.textContent = clock(t);
                    mixTime.current = t;
                    const a = takeAudio.current;
                    if (a && needsResync(a.currentTime, takeTime(t, takeOffset))) a.currentTime = takeTime(t, takeOffset);
                  }}
                />
              </div>
            ) : (
              <p className="px-4 py-10 text-ui text-n2">This song has no finished version yet, so there is nothing to show on the timeline.</p>
            )}
            {current && p.voice && (
              <VoiceLane
                versionNumber={current.version_number}
                takes={p.voice.takes}
                onUpload={p.voice.onUpload}
                onDelete={p.voice.onDelete}
                playWith={{ selectedId: take?.id ?? null, onSelect: setTakeId, volume: takeVolume, onVolume: setTakeVolume }}
              />
            )}
            {take?.audio_url && <audio ref={takeAudio} src={take.audio_url} preload="auto" hidden data-testid="take-audio" />}
            <p className="px-4 pt-3 text-caption text-n3">
              This waveform is a sketch from the song’s plan, not the audio. The chat turns your words into edits, saved on this version and listed here with undo and redo. This page does not play or render the edits, so the audio stays as it is.
            </p>
            {edits && <p className="px-4 pt-1.5 text-caption text-n2">{edits.scope_note}</p>}
          </section>

          <aside aria-label="Chat" className="flex min-h-0 flex-col border-l border-n6">
            <ChatDock
              messages={song.messages}
              exchanges={p.exchanges}
              onSend={p.onSend}
              onConfirm={p.onConfirm}
              confirmBlockedBecause={p.busy ? "A version is being made right now." : p.confirmBlockedBecause}
              nextVersion={nextVersion}
            />
          </aside>
        </div>
      </div>
    </>
  );
}
