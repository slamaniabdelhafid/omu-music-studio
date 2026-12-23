"use client";

import { useParams } from "next/navigation";
import { useState } from "react";
import { isActive } from "@/components/song/run-status";
import type { Exchange } from "@/components/studio/chat-dock";
import { StudioView } from "@/components/studio/studio-view";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/states";
import { ApiError } from "@/lib/api/client";
import { gpuBlock } from "@/lib/studio";
import {
  useAddVoiceTake,
  useDeleteVoiceTake,
  useChatEdit,
  useEdits,
  useEditStep,
  useGeneration,
  useGpu,
  useRestoreSnapshot,
  useRevise,
  useSnapshots,
  useSong,
  useTakeSnapshot,
  useVersion,
  useVoiceTakes,
} from "@/lib/api/hooks";
import { useUploadAudio } from "@/lib/api/uploads";

export default function StudioPage() {
  const { songId } = useParams<{ songId: string }>();
  const song = useSong(songId);
  const generation = useGeneration(song.data?.latest_generation_id);
  const hasVersion = !!song.data?.current_version_id;
  const version = useVersion(songId, song.data?.current_version_id);
  const edits = useEdits(songId, hasVersion);
  const chat = useChatEdit(songId);
  const step = useEditStep(songId);
  const revise = useRevise(songId);
  const gpu = useGpu();
  const versionId = song.data?.current_version_id;
  const snapshots = useSnapshots(songId, versionId);
  const takeSnapshot = useTakeSnapshot(songId, versionId);
  const restoreSnapshot = useRestoreSnapshot(songId, versionId);
  const takes = useVoiceTakes(songId, versionId);
  const addTake = useAddVoiceTake(songId, versionId);
  const deleteTake = useDeleteVoiceTake(songId, versionId);
  const upload = useUploadAudio();
  const [exchanges, setExchanges] = useState<Exchange[]>([]);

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

  if (!song.data) return <Skeleton className="h-full rounded-none" />;

  return (
    <StudioView
      song={song.data}
      version={version.data}
      edits={edits.data}
      busy={song.data.status === "generating" || isActive(generation.data)}
      exchanges={exchanges}
      onSend={async (text) => {
        const result = await chat.mutateAsync(text);
        setExchanges((xs) => [...xs, { text, result }]);
        return result;
      }}
      onConfirm={(instruction, proposal) => revise.mutateAsync({ instruction, entry_stage: proposal.entry_stage })}
      confirmBlockedBecause={gpuBlock(gpu.data?.status)}
      onUndo={() => step.mutate(true)}
      onRedo={() => step.mutate(false)}
      stepPending={step.isPending || chat.isPending}
      snapshots={{
        snapshots: snapshots.data,
        onTake: (name) => takeSnapshot.mutateAsync(name),
        onRestore: (id) => restoreSnapshot.mutateAsync(id),
      }}
      voice={{
        takes: takes.data,
        onUpload: async (file) => {
          const asset = await upload(file, "voice_take");
          await addTake.mutateAsync(asset.id);
        },
        onDelete: (id) => deleteTake.mutateAsync(id),
      }}
    />
  );
}
