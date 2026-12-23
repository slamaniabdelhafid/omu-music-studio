"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { PlayerProvider } from "@/components/player/player-provider";
import { reportError } from "@/lib/report-error";

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 15_000, retry: 1, refetchOnWindowFocus: false },
        },
      }),
  );
  // Errors outside React's rendering (event handlers, timers, audio callbacks) don't reach an
  // error boundary and don't break the page; they are still reported (D-131).
  useEffect(() => {
    const onError = (e: ErrorEvent) => reportError(e.error ?? e.message, "uncaught");
    const onRejection = (e: PromiseRejectionEvent) => reportError(e.reason, "rejection");
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onRejection);
    return () => {
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onRejection);
    };
  }, []);
  return (
    <QueryClientProvider client={client}>
      <PlayerProvider>{children}</PlayerProvider>
    </QueryClientProvider>
  );
}
