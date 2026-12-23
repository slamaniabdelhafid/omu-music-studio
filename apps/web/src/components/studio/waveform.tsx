"use client";

import { useEffect, useRef } from "react";
import WaveSurfer from "wavesurfer.js";
import RegionsPlugin from "wavesurfer.js/dist/plugins/regions.esm.js";
import TimelinePlugin from "wavesurfer.js/dist/plugins/timeline.esm.js";
import { clock } from "@/components/song/audio-player";
import type { EffectRegion } from "@/lib/studio";

/** What the transport needs from the lane's audio, without re-rendering on every frame. */
export type WaveformControls = {
  playPause: () => void;
  stop: () => void;
  seek: (seconds: number) => void;
};

export type WaveformProps = {
  /** Signed audio URL; null when the version has no audio to play. */
  url: string | null;
  /** Precomputed peaks (-1..1). With peaks and a duration, wavesurfer draws without decoding. */
  peaks: number[];
  duration: number;
  regions: EffectRegion[];
  label: string;
  onReady: (controls: WaveformControls) => void;
  onPlayingChange: (playing: boolean) => void;
  /** Called on every time update; write to the DOM directly, don't set React state (studio-ui-plan §5). */
  onTime: (seconds: number) => void;
};

// Colours from DESIGN.md's neutral ramp (n4 for the unplayed wave, n1 for played).
const WAVE = "rgba(255,255,255,0.45)";
const PROGRESS = "#ffffff";
const REGION = "rgba(255,255,255,0.08)";

/**
 * One lane's waveform, playhead, click-to-seek, ruler and effect regions, drawn by wavesurfer.js
 * (BSD-3, D-081). Playback lives in wavesurfer's own media element, outside React state.
 */
export function Waveform({ url, peaks, duration, regions, label, onReady, onPlayingChange, onTime }: WaveformProps) {
  const host = useRef<HTMLDivElement>(null);
  const ruler = useRef<HTMLDivElement>(null);
  const ws = useRef<WaveSurfer | null>(null);
  const regionsPlugin = useRef<RegionsPlugin | null>(null);
  const callbacks = useRef({ onReady, onPlayingChange, onTime });
  useEffect(() => {
    callbacks.current = { onReady, onPlayingChange, onTime };
  });

  useEffect(() => {
    if (!host.current || !ruler.current || !duration) return;
    const reg = RegionsPlugin.create();
    const surfer = WaveSurfer.create({
      container: host.current,
      url: url ?? undefined,
      peaks: [peaks],
      duration,
      height: 112,
      waveColor: WAVE,
      progressColor: PROGRESS,
      cursorColor: PROGRESS,
      cursorWidth: 1,
      barWidth: 2,
      barGap: 1,
      barRadius: 1,
      normalize: true,
      dragToSeek: true,
      plugins: [
        reg,
        TimelinePlugin.create({
          container: ruler.current,
          height: 18,
          formatTimeCallback: (s) => clock(s),
          style: { color: "rgba(255,255,255,0.6)", fontSize: "11px" },
        }),
      ],
    });
    ws.current = surfer;
    regionsPlugin.current = reg;
    surfer.on("play", () => callbacks.current.onPlayingChange(true));
    surfer.on("pause", () => callbacks.current.onPlayingChange(false));
    surfer.on("finish", () => callbacks.current.onPlayingChange(false));
    surfer.on("timeupdate", (t) => callbacks.current.onTime(t));
    callbacks.current.onReady({
      playPause: () => void surfer.playPause().catch(() => callbacks.current.onPlayingChange(false)),
      stop: () => surfer.stop(),
      seek: (s) => surfer.setTime(s),
    });
    return () => {
      surfer.destroy();
      ws.current = null;
      regionsPlugin.current = null;
    };
  }, [url, peaks, duration]);

  // Effect regions follow the edit list without rebuilding the waveform. A region added before
  // the lane knows its length is clamped to 0 s by wavesurfer, so wait for "decode" if needed.
  useEffect(() => {
    const surfer = ws.current;
    const reg = regionsPlugin.current;
    if (!surfer || !reg) return;
    const draw = () => {
      reg.clearRegions();
      for (const r of regions) {
        reg.addRegion({ id: r.id, start: r.start, end: r.end, content: r.label, color: REGION, drag: false, resize: false });
      }
    };
    if (surfer.getDuration() > 0) {
      draw();
      return;
    }
    return surfer.once("decode", draw);
  }, [regions, url, peaks, duration]);

  return (
    <div className="flex flex-col">
      <div ref={ruler} aria-hidden />
      <div ref={host} role="img" aria-label={label} className="studio-wave" />
    </div>
  );
}
