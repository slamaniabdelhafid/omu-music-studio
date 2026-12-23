"use client";

import "./globals.css";
import { useEffect } from "react";
import { ErrorState } from "@/components/ui/error-state";
import { reportError } from "@/lib/report-error";

/** The last safety net (D-131): an error in the root layout itself. It replaces the whole
 * document, so it brings its own <html> and <body>; never Next's blank default page. */
export default function GlobalError({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  useEffect(() => reportError(error, "render", error.digest), [error]);
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-black text-white antialiased">
        <title>OMU: something went wrong</title>
        <ErrorState
          title="OMU stopped"
          message="Something went wrong while opening the app. Your songs and files are safe on your server. Try again; if it keeps happening, reload the page."
          detail={error.message || error.digest}
          onRetry={retry}
          back={{ href: "/library", label: "Go to the Library" }}
        />
      </body>
    </html>
  );
}
