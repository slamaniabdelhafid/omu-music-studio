"use client";

import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { SongView } from "@/components/song/song-view";
import { PageShell } from "@/components/ui/page";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/states";
import { ApiError } from "@/lib/api/client";
import { useGeneration, useMe, useQuoteRevision, useRetrySong, useRevise, useSong, useVersion } from "@/lib/api/hooks";

export default function SongPage() {
  return (
    <Suspense>
      <SongScreen />
    </Suspense>
  );
}

function SongScreen() {
  const { songId } = useParams<{ songId: string }>();
  const router = useRouter();
  const pathname = usePathname();
  const wanted = useSearchParams().get("v");

  const song = useSong(songId);
  const me = useMe();
  const generation = useGeneration(song.data?.latest_generation_id);
  const retry = useRetrySong();
  const quote = useQuoteRevision(songId);
  const revise = useRevise(songId);

  // ?v=<number> picks a version; without it, the latest (so a new version shows when it lands).
  const versions = song.data?.versions ?? [];
  const selected =
    versions.find((v) => String(v.version_number) === wanted) ??
    versions.find((v) => v.id === song.data?.current_version_id) ??
    versions.at(-1);
  const version = useVersion(songId, selected?.id);

  if (song.isError) {
    const missing = song.error instanceof ApiError && (song.error.status === 404 || song.error.status === 422);
    return (
      <ErrorState
        title={missing ? "This song isn’t in your library" : "Couldn’t load this song"}
        message={missing ? "It may have been deleted." : "Check your connection and try again."}
        onRetry={missing ? undefined : () => void song.refetch()}
        back={{ href: "/library", label: "Library" }}
      />
    );
  }

  if (!song.data) return <PageSkeleton />;

  const latestId = song.data.current_version_id ?? versions.at(-1)?.id;
  return (
    <SongView
      song={song.data}
      selectedVersionId={selected?.id ?? null}
      onSelectVersion={(id) => {
        const v = versions.find((x) => x.id === id);
        router.replace(v && id !== latestId ? `${pathname}?v=${v.version_number}` : pathname, { scroll: false });
      }}
      version={{
        data: version.data,
        loading: version.isPending,
        error: version.isError,
        onRetry: () => void version.refetch(),
      }}
      generation={generation.data}
      me={me.data ? { credits: me.data.credits, costs: me.data.costs } : undefined}
      retry={{
        run: () => retry.mutate(songId),
        pending: retry.isPending,
        error: retry.error ? (retry.error instanceof ApiError ? retry.error.message : "Couldn’t start again.") : null,
      }}
      onQuote={(instruction) => quote.mutateAsync(instruction)}
      onRevise={async (instruction, q) => {
        await revise.mutateAsync({ instruction, entry_stage: q.entry_stage });
        router.replace(pathname, { scroll: false });
      }}
      onUseTake={async (index) => {
        await revise.mutateAsync({ preferred_candidate_index: index });
        router.replace(pathname, { scroll: false });
      }}
    />
  );
}

function PageSkeleton() {
  return (
    <div aria-hidden className="grid h-full grid-cols-[minmax(0,1fr)_minmax(340px,400px)] max-lg:grid-cols-1">
      <PageShell className="flex flex-col gap-8">
        <Skeleton className="h-4 w-24" />
        <Skeleton className="h-11 w-1/2" />
        <Skeleton className="h-11 w-full rounded-full" />
        {Array.from({ length: 3 }, (_, i) => (
          <Skeleton key={i} className="h-20 w-full rounded-2xl" />
        ))}
      </PageShell>
      <div className="border-l border-n7" />
    </div>
  );
}
