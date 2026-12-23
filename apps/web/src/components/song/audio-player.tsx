"use client";

import { Pause, Play } from "@phosphor-icons/react";
import { cn } from "cn";
import { usePlayer, type Track } from "@/components/player/player-provider";

export function clock(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "0:00";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}:${s.toString().padStart(2, "0")}`;
}

/** Round play/pause button bound to the shared player. */
export function PlayButton({ track, size = "md", className }: { track: Track; size?: "sm" | "md"; className?: string }) {
  const player = usePlayer();
  const playing = player.isCurrent(track.id) && player.playing;
  return (
    <button
      type="button"
      onClick={() => player.toggle(track)}
      aria-label={playing ? `Pause ${track.label}` : `Play ${track.label}`}
      className={cn(
        "grid shrink-0 place-items-center rounded-full bg-white text-black transition-[transform,background-color] duration-150 ease-[var(--ease-out)] hover:bg-white/85 active:scale-[0.97]",
        size === "md" ? "size-11 [&_svg]:size-5" : "size-8 [&_svg]:size-4",
        className,
      )}
    >
      {playing ? <Pause aria-hidden weight="fill" /> : <Play aria-hidden weight="fill" className="translate-x-px" />}
    </button>
  );
}

/** Play button plus scrubber and times; the scrubber follows the shared player when this track is current. */
export function AudioPlayer({ track, duration, className }: { track: Track; duration?: number | null; className?: string }) {
  const player = usePlayer();
  const current = player.isCurrent(track.id);
  const total = current && player.duration ? player.duration : (duration ?? 0);
  const time = current ? player.time : 0;
  // While a different track plays, this one's scrubber rests at the start.
  const failed = current && player.failed;

  return (
    <div className={cn("flex items-center gap-3", className)}>
      <PlayButton track={track} />
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <input
          type="range"
          min={0}
          max={total || 0}
          step={0.1}
          value={time}
          disabled={failed || !total}
          aria-label={`Position in ${track.label}`}
          aria-valuetext={`${clock(time)} of ${clock(total)}`}
          // Seeking works before playing: it cues the track at that point, paused.
          onChange={(e) => {
            const at = Number(e.currentTarget.value);
            if (current) player.seek(at);
            else player.load(track, at, false);
          }}
          className="omu-range w-full"
          style={{ "--fill": `${total ? (time / total) * 100 : 0}%` } as React.CSSProperties}
        />
        <div className="tabular flex justify-between text-caption text-n3">
          <span>{clock(time)}</span>
          <span>{failed ? "Can’t play this file" : clock(total)}</span>
        </div>
      </div>
    </div>
  );
}
