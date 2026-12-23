"use client";

import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";

/** A playable track. `id` identifies the recording (e.g. a version), not the signed URL. */
export type Track = { id: string; src: string; label: string };

type PlayerState = {
  track: Track | null;
  playing: boolean;
  time: number;
  duration: number;
  failed: boolean;
};

type PlayerApi = PlayerState & {
  /** Play this track (or toggle pause if it's the current one). */
  toggle: (track: Track) => void;
  seek: (seconds: number) => void;
  /**
   * Cue a track at a position, playing or paused. Switching between takes uses this to keep
   * the playhead, so the same moment can be heard in each take.
   */
  load: (track: Track, at: number, play: boolean) => void;
  isCurrent: (id: string) => boolean;
};

const PlayerContext = createContext<PlayerApi | null>(null);

const IDLE: PlayerState = { track: null, playing: false, time: 0, duration: 0, failed: false };

/**
 * One audio engine for the whole app, so only one song plays at a time and every play button
 * (library row, song card, takes) controls the same playback.
 */
export function PlayerProvider({ children }: { children: ReactNode }) {
  const audio = useRef<HTMLAudioElement>(null);
  const pendingSeek = useRef<number | null>(null);
  const [state, setState] = useState<PlayerState>(IDLE);
  const patch = useCallback((p: Partial<PlayerState>) => setState((s) => ({ ...s, ...p })), []);

  const toggle = useCallback(
    (track: Track) => {
      const el = audio.current;
      if (!el) return;
      if (state.track?.id === track.id && !state.failed) {
        if (el.paused) void el.play().catch(() => patch({ failed: true }));
        else el.pause();
        return;
      }
      // A new track: signed URLs rotate, so the id (not the URL) decides "same track".
      el.src = track.src;
      pendingSeek.current = null;
      setState({ ...IDLE, track });
      void el.play().catch(() => patch({ failed: true }));
    },
    [patch, state.failed, state.track?.id],
  );

  const load = useCallback(
    (track: Track, at: number, play: boolean) => {
      const el = audio.current;
      if (!el) return;
      if (state.track?.id === track.id && !state.failed) {
        el.currentTime = at;
        patch({ time: at });
      } else {
        el.src = track.src;
        pendingSeek.current = at;
        setState({ ...IDLE, track, time: at });
      }
      if (play) void el.play().catch(() => patch({ failed: true }));
      else el.pause();
    },
    [patch, state.failed, state.track?.id],
  );

  const api = useMemo<PlayerApi>(
    () => ({
      ...state,
      toggle,
      load,
      seek: (seconds) => {
        if (audio.current) audio.current.currentTime = seconds;
        patch({ time: seconds });
      },
      isCurrent: (id) => state.track?.id === id,
    }),
    [load, patch, state, toggle],
  );

  return (
    <PlayerContext.Provider value={api}>
      {children}
      <audio
        ref={audio}
        preload="metadata"
        onPlay={() => patch({ playing: true })}
        onPause={() => patch({ playing: false })}
        onEnded={() => patch({ playing: false })}
        onTimeUpdate={(e) => patch({ time: e.currentTarget.currentTime })}
        onLoadedMetadata={(e) => {
          const el = e.currentTarget;
          if (pendingSeek.current != null) {
            el.currentTime = Math.min(pendingSeek.current, el.duration || pendingSeek.current);
            pendingSeek.current = null;
          }
          patch({ duration: el.duration, time: el.currentTime });
        }}
        onError={() => patch({ failed: true, playing: false })}
      />
    </PlayerContext.Provider>
  );
}

export function usePlayer(): PlayerApi {
  const ctx = useContext(PlayerContext);
  if (!ctx) throw new Error("usePlayer must be used inside <PlayerProvider>");
  return ctx;
}
