"use client";

import { useParams } from "next/navigation";
import { useEffect } from "react";
import { ErrorState } from "@/components/ui/error-state";
import { reportError } from "@/lib/report-error";

/** The Studio failed while showing (D-131). Edits are saved a moment after each change, so what
 * was there a few seconds ago is on the server; Try again reopens the Studio from it. */
export default function StudioError({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  const { songId } = useParams<{ songId: string }>();
  useEffect(() => reportError(error, "render", error.digest), [error]);
  return (
    <div className="h-full overflow-y-auto bg-surface-1">
      <ErrorState
        title="The Studio stopped"
        message={
          <>
            Something went wrong in the Studio. Your recordings and the edits saved before this are safe on your server: OMU saves a moment after every change. <strong className="font-semibold text-n1">Try again</strong> reopens the
            Studio where you were.
          </>
        }
        detail={error.message || error.digest}
        onRetry={retry}
        back={{ href: `/songs/${songId}`, label: "Back to the song" }}
      />
    </div>
  );
}
