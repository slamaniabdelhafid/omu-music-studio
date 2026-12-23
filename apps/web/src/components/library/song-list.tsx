"use client";

import { CircleNotch, Plus, WarningCircle } from "@phosphor-icons/react";
import Link from "next/link";
import { cn } from "cn";
import { PlayButton, clock } from "@/components/song/audio-player";
import { CrewStrip } from "@/components/song/crew-stamps";
import { Banner } from "@/components/ui/banner";
import { Button, buttonVariants } from "@/components/ui/button";
import { PageHeader, PageShell } from "@/components/ui/page";
import { EmptyState, Skeleton } from "@/components/ui/states";
import type { Schemas } from "@/lib/api/client";
import { CREW, roleStates } from "@/lib/crew";
import { relativeTime, SONG_STATUS_LABEL } from "@/lib/format";
import { PERSONAL_MODE } from "@/lib/modes";
import { useState } from "react";

type Song = Schemas["SongSummaryOut"];

/** Primary action with its price (none in personal mode, D-040). The price is full-strength text,
 * split by a hairline. */
export function NewSongButton({ cost, size = "md" }: { cost?: number; size?: "md" | "lg" }) {
  return (
    <Link href="/create" className={buttonVariants({ variant: "primary", size })}>
      <Plus aria-hidden weight="bold" />
      New song
      {!PERSONAL_MODE && cost !== undefined && (
        <span className="tabular border-l border-current/35 pl-2.5 font-normal">{cost} credits</span>
      )}
    </Link>
  );
}

const WAITING = Object.fromEntries(CREW.map((m) => [m.role, "waiting"])) as ReturnType<typeof roleStates>;

export function SongList({
  songs,
  selectedId,
  onSelect,
  loading,
  error,
  onRetry,
  cost,
}: {
  songs: Song[] | undefined;
  selectedId: string | null;
  onSelect: (id: string) => void;
  loading: boolean;
  error: boolean;
  onRetry: () => void;
  cost?: number;
}) {
  // Filter by status (D-186): All, Ready, In the studio, Stopped; only kinds that exist show.
  const [filter, setFilter] = useState<"all" | Song["status"]>("all");
  const counts = (songs ?? []).reduce<Record<string, number>>((m, s) => ({ ...m, [s.status]: (m[s.status] ?? 0) + 1 }), {});
  const kinds = (["ready", "generating", "failed", "draft"] as const).filter((k) => counts[k]);
  const shown = songs && filter !== "all" ? songs.filter((s) => s.status === filter) : songs;
  return (
    <PageShell wide className="min-w-0">
      <section aria-labelledby="library-heading" className="flex min-w-0 flex-col">
        <PageHeader
          title={<span id="library-heading">Library</span>}
          subtitle={songs && songs.length > 0 ? `${songs.length} ${songs.length === 1 ? "song" : "songs"}` : undefined}
          // Creating a song never depends on the list loading.
          actions={!(songs && songs.length === 0) ? <NewSongButton cost={cost} /> : undefined}
        />

        {loading && <ListSkeleton />}

        {error && (
          <Banner
            tone="error"
            actions={
              <Button variant="outline" size="sm" onClick={onRetry}>
                Try again
              </Button>
            }
          >
            We couldn’t reach your library. Check your connection.
          </Banner>
        )}

        {songs && songs.length === 0 && <EmptyLibrary cost={cost} />}

        {songs && songs.length > 0 && kinds.length > 1 && (
          <div role="group" aria-label="Show" className="-mt-3 mb-4 flex flex-wrap gap-2">
            {(["all", ...kinds] as const).map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={filter === k}
                onClick={() => setFilter(k)}
                className={cn(
                  "inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-small transition-[background-color,color,border-color] duration-(--duration-fast)",
                  filter === k ? "border-n1 bg-n1 font-medium text-n9" : "border-n5 text-n2 hover:border-n4 hover:text-n1",
                )}
              >
                {k === "all" ? "All" : SONG_STATUS_LABEL[k]}
                <span className="num text-caption opacity-80">{k === "all" ? songs.length : counts[k]}</span>
              </button>
            ))}
          </div>
        )}

        {shown && shown.length > 0 && (
          <ul className="-mx-3 flex flex-col gap-1">
            {shown.map((song) => {
              const selected = song.id === selectedId;
              const run = song.latest_run;
              const states = run ? roleStates(run.stages, run.current_stage, run.status) : WAITING;
              return (
                <li key={song.id} className="relative">
                  <div
                    className={cn(
                      "grid grid-cols-[2rem_1fr_auto] items-center gap-3 rounded-xl px-3 py-3 transition-[background-color,box-shadow] duration-150 sm:grid-cols-[2rem_1fr_auto_5.5rem] sm:gap-4",
                      // Selected: lifted on surface-2 with a hairline (D-186).
                      selected ? "bg-surface-2 ring-1 ring-n5 ring-inset" : "hover:bg-n8",
                    )}
                  >
                    {song.master_url && song.current_version_id ? (
                      <PlayButton
                        size="sm"
                        className="relative z-10"
                        track={{
                          id: song.current_version_id,
                          src: song.master_url,
                          label: `${song.title}, version ${song.current_version_number}`,
                        }}
                      />
                    ) : (
                      <span aria-hidden className="size-8" />
                    )}
                    {/* The whole row selects the song; the play button sits above this target. The
                        focus ring is drawn on the row (the ::after), not on the text. */}
                    <button
                      type="button"
                      onClick={() => onSelect(song.id)}
                      aria-current={selected ? "true" : undefined}
                      className="min-w-0 text-left after:absolute after:inset-0 after:rounded-2xl focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-n1"
                    >
                      {/* The name in its own direction (an Arabic one is cut at its own end, so its
                          start stays visible), aligned with the column; Arabic letters in Plex (D-185). */}
                      <span dir="auto" className="song-name block truncate text-left text-body font-medium text-n1">{song.title}</span>
                      <span className="mt-1 flex flex-wrap items-center gap-x-1.5 text-small text-n3">
                        <StatusLabel status={song.status} />
                        {song.version_count > 0 && (
                          <span className="num text-caption">
                            · v{song.current_version_number}
                            {song.duration_s ? ` · ${clock(song.duration_s)}` : ""}
                          </span>
                        )}
                      </span>
                    </button>
                    <span className="max-sm:hidden"><CrewStrip states={states} /></span>
                    <time
                      dateTime={song.updated_at}
                      suppressHydrationWarning
                      className="tabular text-right text-caption whitespace-nowrap text-n3 sm:text-small"
                    >
                      {relativeTime(song.updated_at)}
                    </time>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </PageShell>
  );
}

function StatusLabel({ status }: { status: Song["status"] }) {
  // A dot (or a spinner) and a word (D-186): never colour alone; failure keeps the error colour.
  if (status === "generating")
    return (
      <span className="flex items-center gap-1.5 text-n1">
        <CircleNotch aria-hidden className="size-3.5 text-warn motion-safe:animate-spin" />
        {SONG_STATUS_LABEL[status]}
      </span>
    );
  if (status === "failed")
    return (
      <span className="flex items-center gap-1.5 text-alert">
        <WarningCircle aria-hidden className="size-3.5" />
        {SONG_STATUS_LABEL[status]}
      </span>
    );
  return (
    <span className="flex items-center gap-1.5 text-n2">
      <span aria-hidden className={cn("size-1.5 rounded-full", status === "ready" ? "bg-inst" : "bg-n4")} />
      {SONG_STATUS_LABEL[status]}
    </span>
  );
}

function ListSkeleton() {
  return (
    <ul aria-label="Loading your library" className="-mx-3 flex flex-col gap-0.5">
      {["w-[62%]", "w-[48%]", "w-[71%]", "w-[55%]"].map((w) => (
        <li key={w} className="grid grid-cols-[2rem_1fr_auto] items-center gap-3 rounded-xl px-3 py-3 sm:grid-cols-[2rem_1fr_auto_5.5rem] sm:gap-4">
          <Skeleton className="size-8 rounded-full" />
          <span className="flex flex-col gap-2">
            <Skeleton className={`h-4 ${w}`} />
            <Skeleton className="h-3 w-24" />
          </span>
          <Skeleton className="h-3.5 w-[57px] max-sm:hidden" />
          <Skeleton className="h-3 w-16 justify-self-end" />
        </li>
      ))}
    </ul>
  );
}

function EmptyLibrary({ cost }: { cost?: number }) {
  return (
    <EmptyState title="No songs yet" action={<NewSongButton cost={cost} size="lg" />}>
      Describe the song you hear in your head. Your director, arranger, session crew, critic, mixer and mastering
      engineer take it from there.
    </EmptyState>
  );
}
