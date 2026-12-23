"use client";

import { CircleNotch, Microphone, SpeakerHigh, WarningCircle } from "@phosphor-icons/react";
import { cn } from "cn";
import { ConfirmDelete } from "@/components/ideas/confirm-delete";
import { PlayButton } from "@/components/song/audio-player";
import { AudioFileButton } from "@/components/ideas/audio-file-button";
import type { Schemas } from "@/lib/api/client";

type Take = Schemas["VoiceTakeOut"];

/**
 * "My vocal" (OMU_CHANGES §7a, D-094): your takes recorded over this version's guide, each with
 * the check OMU ran (timing against the guide, level, clipping). The takes belong to this version
 * (D-090). They aren't mixed into playback yet; that comes with preview and render.
 */
export type PlayWithMix = {
  /** The take that plays along with the mix, or null for none. */
  selectedId: string | null;
  onSelect: (takeId: string | null) => void;
  volume: number; // 0..1
  onVolume: (volume: number) => void;
};

export function VoiceLane({
  versionNumber,
  takes,
  onUpload,
  onDelete,
  playWith,
}: {
  versionNumber: number;
  takes: Take[] | undefined;
  onUpload: (file: File) => Promise<unknown>;
  onDelete?: (takeId: string) => Promise<unknown>;
  playWith?: PlayWithMix;
}) {
  return (
    <section aria-labelledby="voice-lane-heading" className="flex flex-col gap-3 border-b border-n6 px-4 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="voice-lane-heading" className="flex items-center gap-1.5 text-ui font-semibold text-n1">
          <Microphone aria-hidden className="size-4" />
          My vocal{" "}
          <span className="font-normal text-n3">· takes on version {versionNumber}</span>
        </h2>
        <AudioFileButton label="Add a take" onFile={onUpload} />
      </div>
      {takes === undefined ? (
        <p className="text-caption text-n3">Loading takes…</p>
      ) : takes.length === 0 ? (
        <p className="text-caption text-n2">Record yourself singing over this version, then add the file here. OMU checks its timing against the song.</p>
      ) : (
        <ul aria-label="Voice takes" className="flex flex-col gap-2">
          {takes.map((t, i) => {
            const notes = (t.check.notes as string[] | undefined) ?? [];
            return (
              <li key={t.id} className="flex items-start gap-3 rounded-xl border border-n6 px-3 py-2">
                {t.audio_url && <PlayButton size="sm" track={{ id: t.id, src: t.audio_url, label: `voice take ${i + 1}` }} />}
                <div className="flex min-w-0 flex-col gap-0.5">
                  <span className="text-ui text-n1">Take {i + 1}</span>
                  {t.status === "pending" && (
                    <span role="status" className="flex items-center gap-1.5 text-caption text-n2">
                      <CircleNotch aria-hidden className="size-3.5 motion-safe:animate-spin" />
                      Checking against the guide…
                    </span>
                  )}
                  {t.status === "failed" && (
                    <span role="alert" className="flex items-center gap-1.5 text-caption text-alert">
                      <WarningCircle aria-hidden className="size-3.5" />
                      {t.error ?? "Couldn’t check this take."}
                    </span>
                  )}
                  {t.status === "ready" && (
                    <ul aria-label={`Check of take ${i + 1}`} className="text-caption text-n2">
                      {notes.map((n, j) => (
                        <li key={j}>{n}</li>
                      ))}
                    </ul>
                  )}
                  {playWith && t.status === "ready" && t.audio_url && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-3">
                      <button
                        type="button"
                        aria-pressed={playWith.selectedId === t.id}
                        onClick={() => playWith.onSelect(playWith.selectedId === t.id ? null : t.id)}
                        className={cn(
                          "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-caption transition-[background-color,border-color] duration-150",
                          playWith.selectedId === t.id ? "border-n2 bg-n7 text-n1" : "border-n5 text-n2 hover:border-n3 hover:text-n1",
                        )}
                      >
                        <SpeakerHigh aria-hidden className="size-3.5" />
                        {playWith.selectedId === t.id ? "Plays with the mix" : "Play with the mix"}
                      </button>
                      {playWith.selectedId === t.id && (
                        <label className="flex items-center gap-2 text-caption text-n2">
                          Take volume
                          <input
                            type="range"
                            min={0}
                            max={1}
                            step={0.05}
                            value={playWith.volume}
                            onChange={(e) => playWith.onVolume(Number(e.currentTarget.value))}
                            aria-valuetext={`${Math.round(playWith.volume * 100)} %`}
                            className="omu-range w-28"
                            style={{ "--fill": `${playWith.volume * 100}%` } as React.CSSProperties}
                          />
                        </label>
                      )}
                    </div>
                  )}
                  {onDelete && (
                    <ConfirmDelete what={`take ${i + 1}`} detail="Its recording is removed too." onDelete={() => onDelete(t.id)} />
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
