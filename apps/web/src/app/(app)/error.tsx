"use client";

import { useEffect } from "react";
import { ErrorState } from "@/components/ui/error-state";
import { reportError } from "@/lib/report-error";

/** Any screen inside the app frame that fails while showing (D-131): the menu stays, the
 * screen says what happened and offers to try again. */
export default function AppError({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  useEffect(() => reportError(error, "render", error.digest), [error]);
  return (
    <ErrorState
      title="This screen stopped working"
      message="Something went wrong while showing it. Your songs and files are safe. Try again; if it happens again, go back to the Library."
      detail={error.message || error.digest}
      onRetry={retry}
      back={{ href: "/library", label: "Back to the Library" }}
    />
  );
}
