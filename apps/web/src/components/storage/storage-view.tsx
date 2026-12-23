"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { PageHeader, PageShell } from "@/components/ui/page";
import { EmptyState, Skeleton } from "@/components/ui/states";
import { ApiError, type Schemas } from "@/lib/api/client";
import { useCleanupConfirm, useCleanupPreview, useStorage } from "@/lib/api/hooks";

type Overview = Schemas["StorageOverviewOut"];
type SongUsage = Schemas["SongStorageOut"];
type Preview = Schemas["CleanupPreviewOut"];

/** Bytes as the owner reads them: MB below a gigabyte, GB above. */
export function size(bytes: number | null | undefined): string {
  if (bytes == null) return "unknown";
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

const GROUPS = ["takes", "stems", "mixes", "masters", "previews"] as const;

/** Storage on this PC (D-053): what's used, what's free, per song, and the manual cleanup of
 * unchosen takes. Nothing is ever removed without the confirm step. */
export function StorageView() {
  const storage = useStorage();
  return (
    <PageShell>
      <PageHeader
        title="Storage"
        subtitle={
          <span className="block max-w-[60ch] text-body text-n2">
            Every take, stem, mix and master is kept on your server as FLAC, with a small MP3 for playback. Nothing is
            removed unless you ask.
          </span>
        }
      />
      {storage.isPending && (
        <div role="status" aria-label="Measuring storage" className="flex flex-col gap-6">
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            {Array.from({ length: 4 }, (_, i) => (
              <Skeleton key={i} className="h-24 rounded-xl" />
            ))}
          </div>
          <Skeleton className="h-40" />
        </div>
      )}
      {storage.isError && (
        <Banner
          tone="error"
          actions={
            <Button variant="outline" size="sm" onClick={() => void storage.refetch()}>
              Try again
            </Button>
          }
        >
          Couldn’t read storage.
        </Banner>
      )}
      {storage.data && <Summary data={storage.data} />}
    </PageShell>
  );
}

function Summary({ data }: { data: Overview }) {
  const low = data.free_bytes != null && data.min_free_bytes != null && data.free_bytes < 2 * data.min_free_bytes;
  return (
    <div className="flex flex-col gap-8">
      <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Used by OMU" value={size(data.total_bytes)} />
        <Stat label="Free on this disk" value={size(data.free_bytes)} warn={low} />
        <Stat label="Not in any song" value={size(data.unattached_bytes)} />
        <Stat label="Waiting GPU downloads" value={size(data.spool_bytes)} />
      </dl>
      <Split data={data} />
      {low && (
        <Banner tone="warn">The disk is getting full: OMU stops saving new audio below {size(data.min_free_bytes)} free.</Banner>
      )}
      {data.songs.length === 0 ? (
        <EmptyState title="Nothing stored yet">No songs yet, so there is nothing to clean up.</EmptyState>
      ) : (
        // Wider than a phone: the table scrolls sideways in its own box (D-186). `relative` keeps the
        // visually hidden caption inside that box, so the page itself never scrolls sideways (D-194).
        <div className="relative -mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
        <table className="w-full min-w-[40rem] border-collapse text-left text-ui">
          <caption className="sr-only">Storage used per song</caption>
          <thead>
            <tr className="border-b border-n5 label">
              <th scope="col" className="w-full py-2.5 pr-6 font-medium">Song</th>
              <th scope="col" className="py-2.5 pr-6 text-right font-medium">Total</th>
              {GROUPS.map((g) => (
                <th key={g} scope="col" className="py-2.5 pr-6 text-right font-medium">
                  {g}
                </th>
              ))}
              <th scope="col" className="py-2.5 font-medium">
                <span className="sr-only">Clean up</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {data.songs.map((s) => (
              <SongRow key={s.song_id} song={s} />
            ))}
          </tbody>
        </table>
        </div>
      )}
    </div>
  );
}

// What the space is made of (D-194): one bar, the real byte counts, a legend with the numbers.
// Shades of cream only (no colour carries meaning; each part is named in the legend).
const SHADES = ["bg-n1", "bg-n2", "bg-n3", "bg-n4", "bg-n5"];
function Split({ data }: { data: Overview }) {
  const total = GROUPS.reduce((t, g) => t + (data.by_group[g] ?? 0), 0);
  if (!total) return null;
  return (
    <figure className="flex flex-col gap-3">
      <figcaption className="label">What the space is made of</figcaption>
      <div aria-hidden className="flex h-2.5 w-full overflow-hidden rounded-full bg-n7">
        {GROUPS.map((g, i) => (
          <span key={g} className={SHADES[i]} style={{ width: `${((data.by_group[g] ?? 0) / total) * 100}%` }} />
        ))}
      </div>
      <ul className="flex flex-wrap gap-x-6 gap-y-2 text-ui text-n2">
        {GROUPS.map((g, i) => (
          <li key={g} className="flex items-center gap-2">
            <span aria-hidden className={`size-2.5 rounded-full ${SHADES[i]}`} />
            <span className="capitalize">{g}</span>
            <span className="num text-n1">{size(data.by_group[g] ?? 0)}</span>
          </li>
        ))}
      </ul>
    </figure>
  );
}

function Stat({ label, value, warn = false }: { label: string; value: string; warn?: boolean }) {
  return (
    <div className="flex flex-col gap-1.5 rounded-xl border border-n6 bg-surface-1 px-5 py-4">
      <dt className="label">{label}</dt>
      <dd className={`tabular text-title ${warn ? "text-warn" : "text-n1"}`}>{value}</dd>
    </div>
  );
}

function SongRow({ song }: { song: SongUsage }) {
  const preview = useCleanupPreview();
  const confirm = useCleanupConfirm();
  const [pending, setPending] = useState<Preview | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const error = preview.error ?? confirm.error;
  // Keyboard (D-197): the question takes focus on its safe button; Escape closes it; closing
  // gives focus back to the clean-up button.
  const askButton = useRef<HTMLButtonElement>(null);
  const keepButton = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);
  useEffect(() => {
    if (pending) keepButton.current?.focus();
    else if (refocus.current) {
      refocus.current = false;
      askButton.current?.focus();
    }
  }, [pending]);
  const close = () => {
    refocus.current = true;
    setPending(null);
  };

  const ask = () => {
    setDone(null);
    preview.mutate(song.song_id, { onSuccess: (p) => setPending(p) });
  };
  const remove = () => {
    if (!pending) return;
    confirm.mutate(
      { songId: song.song_id, token: pending.token },
      {
        onSuccess: (r) => {
          setPending(null);
          setDone(`Removed ${r.removed_files} files, freed ${size(r.freed_bytes)}.`);
        },
        // A changed list (409) or an expired preview: show it and let the owner preview again.
        onError: () => setPending(null),
      },
    );
  };

  return (
    <>
      <tr className="border-b border-n6 align-top transition-colors hover:bg-n8">
        <th scope="row" className="min-w-[11rem] py-3 pr-6 font-normal">
          <Link href={`/songs/${song.song_id}`} className="text-n1 hover:underline">
            <bdi className="song-name">{song.title}</bdi>
          </Link>
        </th>
        <td className="num py-3 pr-6 text-right whitespace-nowrap text-n1">{size(song.total_bytes)}</td>
        {GROUPS.map((g) => (
          <td key={g} className="num py-3 pr-6 text-right whitespace-nowrap text-n2">
            {song.by_group[g] ? size(song.by_group[g]) : "–"}
          </td>
        ))}
        <td className="py-2 text-right whitespace-nowrap">
          {song.unchosen_take_bytes > 0 && !pending && (
            <Button ref={askButton} variant="outline" size="sm" onClick={ask} disabled={preview.isPending}>
              {preview.isPending ? "Checking…" : `Clean up unchosen takes (${size(song.unchosen_take_bytes)})`}
            </Button>
          )}
        </td>
      </tr>
      {(pending || done || error) && (
        <tr className="border-b border-n6">
          <td colSpan={GROUPS.length + 3} className="pb-4">
            {pending && (
              <div
                role="alertdialog"
                aria-label={`Clean up ${song.title}`}
                className="flex flex-wrap items-center gap-4 pt-1"
                onKeyDown={(e) => {
                  if (e.key === "Escape" && !confirm.isPending) {
                    e.stopPropagation();
                    close();
                  }
                }}
              >
                <p className="text-ui text-n1">
                  {pending.files.length === 0
                    ? "Nothing to remove: every take is used by a version."
                    : `Remove ${pending.files.length} files (${size(pending.total_bytes)}): the audio of takes no version uses, and their MP3s. Their scores stay. This can’t be undone.`}
                </p>
                {pending.files.length > 0 && (
                  <Button variant="primary" size="sm" onClick={remove} disabled={confirm.isPending}>
                    {confirm.isPending ? "Removing…" : `Remove ${pending.files.length} files`}
                  </Button>
                )}
                <Button ref={keepButton} variant="ghost" size="sm" onClick={close} disabled={confirm.isPending}>
                  {pending.files.length > 0 ? "Keep them" : "Close"}
                </Button>
              </div>
            )}
            {done && (
              <Banner tone="info" compact className="mt-1 rounded-lg">
                {done}
              </Banner>
            )}
            {error && !pending && (
              <Banner tone="error" compact className="mt-1 rounded-lg">
                {error instanceof ApiError ? error.message : "Something went wrong."} Nothing else was removed.
              </Banner>
            )}
          </td>
        </tr>
      )}
    </>
  );
}
