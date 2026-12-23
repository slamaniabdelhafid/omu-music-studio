"use client";

import { useRouter } from "next/navigation";
import { CreateView } from "@/components/create/create-view";
import { ApiError } from "@/lib/api/client";
import { useCreateSong, useMe, useVoices } from "@/lib/api/hooks";

function messageFor(error: unknown): string | null {
  if (!error) return null;
  if (error instanceof ApiError) {
    if (error.status === 402) return "You don’t have enough credits for a new song.";
    if (error.status === 422) return `Something in the brief needs a fix: ${error.message}`;
    return error.message;
  }
  return "Couldn’t send it to the crew. Check your connection and try again.";
}

export default function CreatePage() {
  const router = useRouter();
  const me = useMe();
  const create = useCreateSong();
  const voices = useVoices();
  return (
    <CreateView
      credits={me.data?.credits}
      cost={me.data?.costs.full_generation}
      takes={me.data?.takes_per_song ?? 3}
      voices={voices.data}
      voicesFailed={voices.isError}
      submitting={create.isPending}
      error={messageFor(create.error)}
      onSubmit={(body, { onSent }) =>
        create.mutate(body, {
          onSuccess: (res) => {
            onSent();
            router.push(`/library?song=${res.song_id}`);
          },
        })
      }
    />
  );
}
