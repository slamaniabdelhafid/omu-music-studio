"use client";

import { Trash } from "@phosphor-icons/react";
import { useEffect, useRef, useState } from "react";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { chatError } from "@/lib/studio";

/**
 * Delete in two steps (D-098): the first press asks, saying what goes with it; only the second
 * deletes. The API's reason is shown if it refuses (for example, a take still in use). Keyboard
 * (D-197): asking puts focus on Cancel, the safe choice; Escape cancels; cancelling returns focus
 * to the Delete button.
 */
export function ConfirmDelete({ what, detail, onDelete }: { what: string; detail: string; onDelete: () => Promise<unknown> }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);

  useEffect(() => {
    if (asking) cancelButton.current?.focus();
    else if (refocus.current) {
      refocus.current = false;
      trigger.current?.focus();
    }
  }, [asking]);

  function cancel() {
    refocus.current = true;
    setAsking(false);
  }

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await onDelete();
    } catch (err) {
      setError(chatError(err));
      setAsking(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-1.5">
      {asking ? (
        <div
          className="flex flex-wrap items-center gap-2"
          onKeyDown={(e) => {
            if (e.key === "Escape" && !busy) {
              e.stopPropagation();
              cancel();
            }
          }}
        >
          <p className="text-caption text-n2">
            Delete {what}? {detail}
          </p>
          <Button size="sm" onClick={() => void remove()} disabled={busy}>
            {busy ? "Deleting" : "Delete"}
          </Button>
          <Button ref={cancelButton} size="sm" variant="ghost" onClick={cancel} disabled={busy}>
            Cancel
          </Button>
        </div>
      ) : (
        <Button ref={trigger} size="sm" variant="ghost" className="self-start" onClick={() => setAsking(true)} aria-label={`Delete ${what}`}>
          <Trash aria-hidden />
          Delete
        </Button>
      )}
      {error && (
        <Banner tone="error" compact className="rounded-lg">
          {error}
        </Banner>
      )}
    </div>
  );
}
