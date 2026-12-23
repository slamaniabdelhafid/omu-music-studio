"use client";

import { useParams } from "next/navigation";
import { StudioDaw } from "@/components/daw/studio-daw";

/** OMU Studio (D-118): the song as a multitrack project: stems, recording, editing, effects,
 * processing and export. The chat edit engine's Studio is at ./edits. */
export default function StudioPage() {
  const { songId } = useParams<{ songId: string }>();
  return <StudioDaw songId={songId} />;
}
