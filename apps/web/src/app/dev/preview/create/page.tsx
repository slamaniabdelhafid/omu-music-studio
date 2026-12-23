"use client";

/**
 * Development-only design preview of Create Song (no account). 404s in production (see
 * ../../layout.tsx). ?state=ready|short (not enough credits)|error|novoice (voice conversion off). Uploads need a signed-in API,
 * so the attach controls render but uploading from this preview fails by design.
 */
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { CreateView } from "@/components/create/create-view";
import { AppRailView } from "@/components/shell/app-rail";

function Preview() {
  const state = useSearchParams().get("state") ?? "ready";
  const credits = state === "short" ? 3 : 142;
  return (
    <div className="flex h-dvh overflow-hidden">
      <AppRailView pathname="/create" me={{ credits, plan: "pro" }} showAccount={false} />
      <main className="min-w-0 flex-1 overflow-y-auto max-sm:pb-16">
        <CreateView
          credits={credits}
          cost={5}
          takes={3}
          voices={{
            conversion: state !== "novoice",
            disclosure: "Vocals: AI-converted to the owner's own voice. Music: AI-generated.",
            profiles: [{ id: "preview", name: "My voice", status: "ready", converter: "applio" }],
          }}
          submitting={false}
          error={state === "error" ? "Couldn’t send it to the crew. Check your connection and try again." : null}
          onSubmit={() => {}}
        />
      </main>
    </div>
  );
}

export default function CreatePreviewPage() {
  return (
    <Suspense>
      <Preview />
    </Suspense>
  );
}
