"use client";

import { ArrowLeft, CircleNotch } from "@phosphor-icons/react";
import Link from "next/link";
import { PlayButton } from "@/components/song/audio-player";
import { AudioFileButton } from "@/components/ideas/audio-file-button";
import { ConfirmDelete } from "@/components/ideas/confirm-delete";
import { Banner } from "@/components/ui/banner";
import { PageHeader, PageShell } from "@/components/ui/page";
import { EmptyState, Skeleton } from "@/components/ui/states";
import type { Schemas } from "@/lib/api/client";

type Idea = Schemas["MelodyIdeaOut"];
type HeardNote = { name: string; start_s: number; duration_s: number; midi: number; confidence: number };

/**
 * Hum ideas for a song (OMU_CHANGES §8, D-093): upload a hummed or sung melody, see the notes OMU
 * heard, and play them back as plain tones next to the recording. Nothing is generated.
 */
export function IdeasView({
  songId,
  title,
  ideas,
  onUpload,
  onDelete,
  loadFailed,
  onRetry,
}: {
  songId: string;
  title: string;
  ideas: Idea[] | undefined;
  onUpload: (file: File) => Promise<unknown>;
  onDelete?: (ideaId: string) => Promise<unknown>;
  /** The ideas couldn't be loaded: say so instead of an endless skeleton. */
  loadFailed?: boolean;
  onRetry?: () => void;
}) {
  return (
    <PageShell className="flex flex-col gap-8">
      <PageHeader
        back={
          <Link href={`/songs/${songId}`} className="flex min-h-6 items-center gap-1.5 self-start text-ui text-n2 transition-colors hover:text-n1">
            <ArrowLeft aria-hidden className="size-4" />
            <bdi className="song-name">{title}</bdi>
          </Link>
        }
        title="Melody ideas"
        subtitle={
          <span className="block max-w-prose text-n2">
            Hum or sing an idea and OMU writes down the notes it hears. The plain preview plays those notes back as simple tones, so you can
            tell whether it heard you right. The notes stay with the song; OMU does not make music from them.
          </span>
        }
        actions={<AudioFileButton label="Upload a hum" onFile={onUpload} />}
      />


      {ideas === undefined && loadFailed ? (
        <div role="alert" className="flex flex-col items-start gap-3 text-body text-n2">
          Couldn’t load the ideas. Your uploads are safe.
          {onRetry && (
            <button type="button" onClick={onRetry} className="text-ui text-n1 underline underline-offset-4">
              Try again
            </button>
          )}
        </div>
      ) : ideas === undefined ? (
        <div aria-label="Loading ideas" className="flex flex-col gap-4">
          <Skeleton className="h-5 w-24" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : ideas.length === 0 ? (
        <EmptyState title="No ideas for this song yet.">Upload a hummed or sung clip and the notes OMU hears will show up here.</EmptyState>
      ) : (
        // Wide screens (D-194): ideas sit side by side as cards instead of one narrow column.
        <ol aria-label="Ideas" className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,24rem),1fr))] items-start gap-4">
          {ideas.map((idea, i) => (
            <li key={idea.id} className="flex flex-col gap-3 rounded-xl border border-n6 bg-surface-1 p-5">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                <h2 className="text-heading font-semibold text-n1">Idea {i + 1}</h2>
                {idea.status === "ready" && (
                  <span className="text-ui text-n2">
                    {idea.notes.length} note{idea.notes.length === 1 ? "" : "s"}
                    {idea.key_hint ? ` · sounds like ${idea.key_hint}` : ""}
                  </span>
                )}
              </div>
              {idea.status === "pending" && (
                <p role="status" className="flex items-center gap-2 text-ui text-n2">
                  <CircleNotch aria-hidden className="size-4 motion-safe:animate-spin" />
                  Listening for notes… The first idea after OMU starts can take a minute or two while the pitch tracker gets ready.
                </p>
              )}
              {idea.status === "failed" && (
                <Banner tone="error">{idea.error ?? "Couldn’t read this one."}</Banner>
              )}
              <div className="flex flex-wrap gap-6">
                {idea.audio_url && (
                  <span className="flex items-center gap-2 text-ui text-n2">
                    <PlayButton size="sm" track={{ id: `${idea.id}-hum`, src: idea.audio_url, label: `your hum, idea ${i + 1}` }} />
                    Your hum
                  </span>
                )}
                {idea.preview_url && (
                  <span className="flex items-center gap-2 text-ui text-n2">
                    <PlayButton
                      size="sm"
                      track={{ id: `${idea.id}-preview`, src: idea.preview_url, label: `plain preview of the notes, idea ${i + 1}` }}
                    />
                    Plain preview
                  </span>
                )}
              </div>
              {onDelete && (
                <ConfirmDelete what={`idea ${i + 1}`} detail="Its recording and preview are removed too." onDelete={() => onDelete(idea.id)} />
              )}
              {idea.status === "ready" && idea.notes.length === 0 && (
                <p className="text-ui text-n2">No clear notes heard. Try humming closer to the microphone, one note at a time.</p>
              )}
              {idea.notes.length > 0 && (
                <table className="tabular w-full max-w-md text-ui">
                  <caption className="sr-only">Notes heard in idea {i + 1}</caption>
                  <thead>
                    <tr className="text-left text-caption text-n3">
                      <th scope="col" className="py-1 font-normal">Note</th>
                      <th scope="col" className="py-1 font-normal">Starts</th>
                      <th scope="col" className="py-1 font-normal">Length</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(idea.notes as HeardNote[]).map((n, j) => (
                      <tr key={j} className="border-t border-n7 text-n1">
                        <td className="py-1">{n.name}</td>
                        <td className="py-1 text-n2">{n.start_s.toFixed(2)} s</td>
                        <td className="py-1 text-n2">{n.duration_s.toFixed(2)} s</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </li>
          ))}
        </ol>
      )}
    </PageShell>
  );
}
