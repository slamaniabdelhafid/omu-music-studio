"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { SongCard } from "@/components/library/song-card";
import { SongList } from "@/components/library/song-list";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/states";
import { ApiError } from "@/lib/api/client";
import { useGeneration, useMe, useRetrySong, useSong, useSongs } from "@/lib/api/hooks";

export default function LibraryPage() {
  return (
    <Suspense>
      <Library />
    </Suspense>
  );
}

function Library() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const songs = useSongs();
  const me = useMe();
  const retry = useRetrySong();

  const selectedId = params.get("song") ?? songs.data?.[0]?.id ?? null;
  const song = useSong(selectedId);
  const generation = useGeneration(song.data?.latest_generation_id);
  const empty = songs.data?.length === 0;
  // The error's way out: another song (the bare list would select the same failing one).
  const other = songs.data?.find((x) => x.id !== selectedId);

  return (
    <div className={empty ? "min-h-full" : "grid min-h-full grid-cols-1 xl:grid-cols-[minmax(520px,1fr)_minmax(400px,480px)]"}>
      <SongList
        songs={songs.data}
        selectedId={selectedId}
        onSelect={(id) => router.replace(`${pathname}?song=${id}`, { scroll: false })}
        loading={songs.isPending}
        error={songs.isError}
        onRetry={() => void songs.refetch()}
        cost={me.data?.costs.full_generation}
      />
      {!empty && (
        <aside aria-label="Selected song" className="border-t border-n6 px-4 pt-8 pb-16 sm:px-8 xl:border-t-0 xl:border-l">
          {song.data ? (
            <SongCard
              song={song.data}
              generation={generation.data}
              costs={me.data?.costs}
              onRetry={() => retry.mutate(song.data.id)}
              retrying={retry.isPending}
              retryError={retry.error instanceof ApiError ? retry.error.message : retry.error ? "Couldn’t start again." : null}
            />
          ) : song.isError ? (
            <ErrorState
              title="Couldn’t open this song"
              message="It may have been deleted, or the server didn’t answer. Your other songs are safe."
              onRetry={() => void song.refetch()}
              back={other ? { href: `${pathname}?song=${other.id}`, label: "Open another song" } : undefined}
            />
          ) : (
            (songs.isPending || song.isPending) && <CardSkeleton />
          )}
        </aside>
      )}
    </div>
  );
}

function CardSkeleton() {
  return (
    <div aria-hidden className="flex flex-col gap-8">
      <div className="flex flex-col gap-2">
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-4 w-24" />
      </div>
      <Skeleton className="h-11 w-full rounded-full" />
      <div className="grid grid-cols-3 gap-2.5">
        {Array.from({ length: 6 }, (_, i) => (
          <Skeleton key={i} className="h-[68px]" />
        ))}
      </div>
    </div>
  );
}
