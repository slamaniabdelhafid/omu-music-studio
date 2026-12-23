"use client";

import { ArrowLeft, MusicNotes, SlidersHorizontal } from "@phosphor-icons/react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { usePlayer } from "@/components/player/player-provider";
import { AudioPlayer, clock } from "@/components/song/audio-player";
import { DownloadLink } from "@/components/song/download-link";
import { Plan } from "@/components/song/plan";
import { isActive, RunStatus } from "@/components/song/run-status";
import { Session } from "@/components/song/session";
import { Takes } from "@/components/song/takes";
import { Banner } from "@/components/ui/banner";
import { Button, buttonVariants } from "@/components/ui/button";
import { PageHeader, PageShell } from "@/components/ui/page";
import { Skeleton } from "@/components/ui/states";
import type { Schemas } from "@/lib/api/client";
import { relativeTime } from "@/lib/format";
import { versionStates } from "@/lib/crew";
import { changeLabel } from "@/lib/revise";
import { CrewStamps } from "@/components/song/crew-stamps";

type Song = Schemas["SongOut"];
type Quote = Schemas["RegenerationQuoteOut"];

export type SongViewProps = {
  song: Song;
  selectedVersionId: string | null;
  onSelectVersion: (id: string) => void;
  version: { data: Schemas["VersionDetailOut"] | undefined; loading: boolean; error: boolean; onRetry: () => void };
  generation: Schemas["GenerationDetailOut"] | undefined;
  me: { credits: number; costs: Schemas["CostsOut"] } | undefined;
  retry: { run: () => void; pending: boolean; error: string | null };
  onQuote: (instruction: string) => Promise<Quote>;
  onRevise: (instruction: string, quote: Quote) => Promise<unknown>;
  onUseTake: (index: number) => Promise<unknown>;
};

/**
 * One song as a session sheet: the chosen version (player, takes, plan) on the left; the
 * session log with "Ask for a change" on the right. Revisions make a new version of this song.
 */
export function SongView(props: SongViewProps) {
  const { song, selectedVersionId, onSelectVersion, generation, me, retry } = props;
  const player = usePlayer();
  const current = song.versions.find((v) => v.id === song.current_version_id) ?? song.versions.at(-1);
  const selected = song.versions.find((v) => v.id === selectedVersionId) ?? current;
  const busy = song.status === "generating" || isActive(generation);
  const failed = !busy && generation?.status === "failed";
  const nextNumber = (song.versions.at(-1)?.version_number ?? 0) + 1;
  const isLatest = !!selected && selected.id === current?.id;

  // Space pauses or resumes what's playing (a take or this version), or starts this version;
  // never when focus is on something space already operates.
  const toggleRef = useRef<() => void>(() => {});
  useEffect(() => {
    toggleRef.current = () => {
      if (player.track) player.toggle(player.track);
      else if (selected?.master_url)
        player.toggle({ id: selected.id, src: selected.master_url, label: `${song.title}, version ${selected.version_number}` });
    };
  });
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const el = e.target instanceof Element ? e.target : null;
      if (e.key !== " " || el?.closest("input, textarea, select, button, a, [contenteditable], [role=button]")) return;
      e.preventDefault();
      toggleRef.current();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Announce a version that lands while the page is open ("previous value in state" pattern).
  const [seen, setSeen] = useState(song.versions.length);
  const [announcement, setAnnouncement] = useState("");
  if (seen !== song.versions.length) {
    setSeen(song.versions.length);
    if (song.versions.length > seen && current) setAnnouncement(`Version ${current.version_number} is ready.`);
  }

  return (
    // Two columns from 1024 px; below, the session (chat) follows the song and the page scrolls (D-186).
    <div className="grid h-full grid-cols-[minmax(0,1fr)_minmax(340px,400px)] max-lg:h-auto max-lg:grid-cols-1">
      <p aria-live="polite" className="sr-only">
        {announcement}
      </p>
      <div className="min-w-0 overflow-y-auto max-lg:overflow-visible">
        <PageShell wide className="flex flex-col gap-10">
          <PageHeader
            back={
              <Link href={`/library?song=${song.id}`} className="flex min-h-6 items-center gap-1.5 self-start text-ui text-n2 transition-colors hover:text-n1">
                <ArrowLeft aria-hidden className="size-4" />
                Library
              </Link>
            }
            title={<span dir="auto" className="song-name-serif block text-pretty">{song.title}</span>}
            subtitle={
              selected ? (
                <>
                  Version {selected.version_number} of {song.versions.length} · {changeLabel(selected)} · made{" "}
                  <time dateTime={selected.created_at} suppressHydrationWarning>
                    {relativeTime(selected.created_at)}
                  </time>
                  {selected.duration_s ? ` · ${clock(selected.duration_s)}` : ""}
                </>
              ) : busy ? (
                "The crew is making the first version."
              ) : (
                "No finished version yet."
              )
            }
            actions={
              <>
                {current && (
                  <Link href={`/songs/${song.id}/studio`} className={buttonVariants({ variant: "primary", size: "sm" })}>
                    <SlidersHorizontal aria-hidden />
                    Open in Studio
                  </Link>
                )}
                <Link href={`/songs/${song.id}/ideas`} className={buttonVariants({ variant: "ghost", size: "sm" })}>
                  <MusicNotes aria-hidden />
                  Melody ideas
                </Link>
              </>
            }
          />

          {song.versions.length > 1 && (
            <div role="group" aria-label="Versions" className="-mt-4 flex flex-wrap gap-1">
              {song.versions.map((v) => (
                <Button
                  key={v.id}
                  variant="tool"
                  size="sm"
                  onClick={() => onSelectVersion(v.id)}
                  aria-pressed={v.id === selected?.id}
                  aria-label={`v${v.version_number}${v.id === current?.id ? ", latest" : ""}`}
                  className="tabular min-w-9 rounded-full"
                >
                  v{v.version_number}
                </Button>
              ))}
            </div>
          )}

          {selected?.master_url && (
            <section aria-label={`Listen to version ${selected.version_number}`} className="flex flex-col gap-2">
              <AudioPlayer
                track={{ id: selected.id, src: selected.master_url, label: `${song.title}, version ${selected.version_number}` }}
                duration={selected.duration_s}
              />
              <DownloadLink src={selected.master_url} name={`${song.title}, version ${selected.version_number}`} className="self-start" />
              {!isLatest && current && (
                <p className="text-ui text-n2">
                  You’re listening to an earlier version. Changes always start from the latest, version{" "}
                  {current.version_number}, so takes can’t be switched here.{" "}
                  <Button variant="ghost" size="xs" onClick={() => onSelectVersion(current.id)} className="text-n1 underline">
                    Go to version {current.version_number}
                  </Button>
                </p>
              )}
            </section>
          )}

          {selected && !busy && !failed && <CrewCard version={selected} />}

          {(busy || failed) && (
            <div className="border-y border-n7 py-6">
              <RunStatus
                generation={generation}
                costs={me?.costs}
                heading={busy ? `In the studio: version ${nextNumber}` : "The last run stopped"}
                onRetry={retry.run}
                retrying={retry.pending}
                retryError={retry.error}
              />
            </div>
          )}

          {selected && <VersionBody {...props} selectedId={selected.id} isLatest={isLatest} busy={busy} />}
        </PageShell>
      </div>

      <aside aria-label="Session" className="flex min-h-0 flex-col border-l border-n7 max-lg:min-h-[36rem] max-lg:border-t max-lg:border-l-0">
        <Session
          song={song}
          selectedVersionId={selected?.id ?? null}
          onSelectVersion={onSelectVersion}
          busy={busy}
          credits={me?.credits}
          onQuote={props.onQuote}
          onRevise={props.onRevise}
        />
      </aside>
    </div>
  );
}

function VersionBody({
  song,
  version,
  me,
  onUseTake,
  selectedId,
  isLatest,
  busy,
}: SongViewProps & { selectedId: string; isLatest: boolean; busy: boolean }) {
  if (version.error) {
    return (
      <Banner
        tone="error"
        actions={
          <Button size="sm" variant="secondary" onClick={version.onRetry}>
            Try again
          </Button>
        }
      >
        Couldn’t load the takes and plan for this version.
      </Banner>
    );
  }
  const v = version.data;
  if (!v || v.id !== selectedId) return version.loading ? <BodySkeleton /> : null;
  const chosen = song.versions.find((x) => x.id === selectedId);

  return (
    <>
      {v.takes.length > 0 && (
        <Takes
          takes={v.takes}
          ranking={v.ranking}
          selectedIndex={v.selected_index}
          reason={v.selection_reason}
          versionNumber={v.version_number}
          songTitle={song.title}
          swap={
            !isLatest
              ? { blockedBecause: "Takes can only be switched on the latest version." }
              : busy
                ? { blockedBecause: "You can switch takes once the crew is done." }
                : { cost: me?.costs.cheap_regeneration ?? 1, credits: me?.credits, onUse: onUseTake }
          }
        />
      )}
      <Plan
        version={v}
        track={chosen?.master_url ? { id: chosen.id, src: chosen.master_url, label: `${song.title}, version ${chosen.version_number}` } : null}
        duration={chosen?.duration_s}
        crew={versionStates(v.kind === "create" ? "direction" : v.entry_stage)}
      />
    </>
  );
}

/** The union card for a finished version: who did new work on it, and who kept the earlier work. */
function CrewCard({ version }: { version: Song["versions"][number] }) {
  const states = versionStates(version.kind === "regenerate" ? version.entry_stage : "direction");
  const kept = Object.values(states).includes("kept");
  return (
    <section aria-labelledby="crew-card-heading" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
        <h2 id="crew-card-heading" className="text-ui font-semibold text-n1">
          Crew on version {version.version_number}
        </h2>
        {kept && (
          <p className="text-caption text-n3">
            Done: worked on this version. Kept: carried over from version {version.version_number - 1}.
          </p>
        )}
      </div>
      <CrewStamps states={states} compact />
    </section>
  );
}

function BodySkeleton() {
  return (
    <div aria-hidden className="flex flex-col gap-4">
      <Skeleton className="h-5 w-24" />
      {Array.from({ length: 3 }, (_, i) => (
        <Skeleton key={i} className="h-20 w-full rounded-2xl" />
      ))}
      <Skeleton className="mt-6 h-24 w-full rounded-2xl" />
    </div>
  );
}
