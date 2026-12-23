"use client";

import { useParams } from "next/navigation";
import { IdeasView } from "@/components/ideas/ideas-view";
import { useAddMelodyIdea, useDeleteMelodyIdea, useMelodyIdeas, useSong } from "@/lib/api/hooks";
import { useUploadAudio } from "@/lib/api/uploads";

/** A song's hummed melody ideas (D-093): upload, the notes heard, a plain preview. */
export default function IdeasPage() {
  const { songId } = useParams<{ songId: string }>();
  const song = useSong(songId);
  const ideas = useMelodyIdeas(songId);
  const add = useAddMelodyIdea(songId);
  const remove = useDeleteMelodyIdea(songId);
  const upload = useUploadAudio();
  return (
    <IdeasView
      songId={songId}
      title={song.data?.title ?? "Back to the song"}
      ideas={ideas.data}
      loadFailed={ideas.isError}
      onRetry={() => void ideas.refetch()}
      onUpload={async (file) => {
        const asset = await upload(file, "hum_upload");
        await add.mutateAsync(asset.id);
      }}
      onDelete={(id) => remove.mutateAsync(id)}
    />
  );
}
