"use client";

import { ArrowRight } from "@phosphor-icons/react";
import Link from "next/link";
import { useState } from "react";
import { AudioPlayer } from "@/components/song/audio-player";
import { isActive, RunStatus } from "@/components/song/run-status";
import { Button, buttonVariants } from "@/components/ui/button";
import type { Schemas } from "@/lib/api/client";

type Song = Schemas["SongOut"];
type Generation = Schemas["GenerationDetailOut"];
type Costs = Schemas["CostsOut"];

/**
 * The selected song. "Listen" plays a finished version (any of them); the crew block below
 * shows the latest run: running, how the current version was made, or where it stopped.
 * Not boxed: the column is the card stock, so the stamps are the only framed marks on it.
 */
export function SongCard({
  song,
  generation,
  costs,
  onRetry,
  retrying = false,
  retryError,
}: {
  song: Song;
  generation: Generation | undefined;
  costs: Costs | undefined;
  onRetry: () => void;
  retrying?: boolean;
  retryError?: string | null;
}) {
  const current = song.versions.find((v) => v.id === song.current_version_id) ?? song.versions.at(-1);
  const [chosenId, setChosenId] = useState<string | null>(null);
  const listening = song.versions.find((v) => v.id === chosenId) ?? current;

  const running = isActive(generation);
  const failed = generation?.status === "failed";
  const nextNumber = (song.versions.at(-1)?.version_number ?? 0) + 1;

  return (
    <article aria-labelledby="card-title" className="flex flex-col gap-8">
      <header className="flex flex-col gap-1">
        <h2 id="card-title" dir="auto" className="song-name-serif text-title font-normal tracking-[-0.01em] text-n1">
          {song.title}
        </h2>
        <p className="text-ui text-n3">
          {song.versions.length === 0
            ? "No finished version yet"
            : `${song.versions.length} ${song.versions.length === 1 ? "version" : "versions"}`}
        </p>
      </header>

      {listening?.master_url ? (
        <section aria-labelledby="listen-heading" className="flex flex-col gap-3">
          <div className="flex items-center justify-between gap-3">
            <h3 id="listen-heading" className="text-sm font-semibold text-n1">
              Version {listening.version_number}
              {listening.id === current?.id && song.versions.length > 1 && (
                <span className="font-normal text-n3"> (latest)</span>
              )}
            </h3>
            {song.versions.length > 1 && (
              <div role="group" aria-label="Versions" className="flex gap-1">
                {song.versions.map((v) => (
                  <Button
                    key={v.id}
                    variant="tool"
                    size="xs"
                    onClick={() => setChosenId(v.id)}
                    aria-pressed={v.id === listening.id}
                    className="tabular min-w-8 rounded-full"
                  >
                    v{v.version_number}
                  </Button>
                ))}
              </div>
            )}
          </div>
          <AudioPlayer
            track={{ id: listening.id, src: listening.master_url, label: `${song.title}, version ${listening.version_number}` }}
            duration={listening.duration_s}
          />
        </section>
      ) : (
        <p className="rounded-2xl border border-dashed border-n5 px-4 py-3 text-sm text-n3">
          {running ? "You’ll be able to listen as soon as mastering is done." : "Nothing to play yet."}
        </p>
      )}

      <div className="border-t border-n7 pt-6">
        <RunStatus
          generation={generation}
          costs={costs}
          level="h3"
          heading={
            running
              ? `In the studio: version ${nextNumber}`
              : failed
                ? "The last run stopped"
                : current
                  ? `How version ${current.version_number} was made`
                  : "Your crew"
          }
          onRetry={onRetry}
          retrying={retrying}
          retryError={retryError}
        />
      </div>

      <Link href={`/songs/${song.id}`} className={buttonVariants({ variant: "secondary", className: "self-start" })}>
        Open song
        <ArrowRight aria-hidden />
      </Link>
    </article>
  );
}
