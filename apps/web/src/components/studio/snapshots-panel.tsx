"use client";

import { ArrowCounterClockwise, BookmarkSimple } from "@phosphor-icons/react";
import { useId, useState, type FormEvent } from "react";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/field";
import { EmptyState } from "@/components/ui/states";
import type { Schemas } from "@/lib/api/client";
import { chatError } from "@/lib/studio";

type Snapshot = Schemas["SnapshotOut"];

export type SnapshotsPanelProps = {
  snapshots: Snapshot[] | undefined;
  /** Version number the snapshots belong to (snapshots, like edits, stay on their version). */
  versionNumber: number | null;
  onTake: (name: string) => Promise<unknown>;
  onRestore: (id: string) => Promise<unknown>;
};

/**
 * Snapshots of the edit list (studio-ui-plan §7 step 6): name and take one, list them, restore
 * one. Restoring is two steps, and says that the current list is kept as a snapshot first, as
 * the API does, so nothing is lost.
 */
export function SnapshotsPanel({ snapshots, versionNumber, onTake, onRestore }: SnapshotsPanelProps) {
  const id = useId();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState<"take" | string | null>(null);
  const [asking, setAsking] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  async function run(kind: "take" | string, action: () => Promise<unknown>, message: string) {
    setBusy(kind);
    setError(null);
    setDone(null);
    try {
      await action();
      setDone(message);
      return true;
    } catch (err) {
      setError(chatError(err));
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function take(e: FormEvent) {
    e.preventDefault();
    const n = name.trim();
    if (!n || busy) return;
    if (await run("take", () => onTake(n), `Saved “${n}”.`)) setName("");
  }

  return (
    <section aria-labelledby={`${id}-heading`} className="flex flex-col gap-3 border-t border-n6 px-4 pt-4 pb-5">
      <h2 id={`${id}-heading`} className="flex items-center gap-1.5 text-ui font-semibold text-n1">
        <BookmarkSimple aria-hidden className="size-4" />
        Snapshots
      </h2>
      <form onSubmit={(e) => void take(e)} className="flex flex-col gap-2">
        <label htmlFor={id} className="text-caption text-n2">
          Save the edits as they are now{versionNumber ? ` (version ${versionNumber})` : ""}
        </label>
        <Input
          id={id}
          size="compact"
          value={name}
          onChange={(e) => setName(e.currentTarget.value)}
          maxLength={80}
          placeholder="e.g. before new drums"
        />
        <Button type="submit" size="sm" variant="secondary" disabled={!name.trim() || busy !== null}>
          {busy === "take" ? "Saving" : "Take snapshot"}
        </Button>
      </form>

      {snapshots === undefined ? (
        <p className="text-caption text-n3">Loading snapshots…</p>
      ) : snapshots.length === 0 ? (
        <EmptyState title="No snapshots of this version yet." className="px-4 py-4" />
      ) : (
        <ul aria-label="Saved snapshots" className="flex flex-col gap-1.5">
          {snapshots.map((s) => (
            <li key={s.id} className="flex flex-col gap-1.5 rounded-xl border border-n6 px-2.5 py-2">
              <div className="flex items-baseline justify-between gap-2">
                <span className="min-w-0 truncate text-ui text-n1" title={s.name}>
                  {s.name}
                </span>
                <span className="tabular shrink-0 text-caption text-n3">
                  {s.ops} edit{s.ops === 1 ? "" : "s"}
                </span>
              </div>
              {asking === s.id ? (
                <div className="flex flex-col gap-1.5">
                  <p className="text-caption text-n2">Your current edits are saved as a snapshot first, so nothing is lost.</p>
                  <div className="flex gap-1.5">
                    <Button
                      size="sm"
                      onClick={() =>
                        void run(s.id, () => onRestore(s.id), `Restored “${s.name}”.`).then(() => setAsking(null))
                      }
                      disabled={busy !== null}
                    >
                      {busy === s.id ? "Restoring" : "Restore"}
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setAsking(null)} disabled={busy !== null}>
                      Cancel
                    </Button>
                  </div>
                </div>
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  className="self-start"
                  onClick={() => setAsking(s.id)}
                  disabled={busy !== null}
                  aria-label={`Restore ${s.name}`}
                >
                  <ArrowCounterClockwise aria-hidden />
                  Restore
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {done && (
        <Banner tone="info" compact className="rounded-lg">
          {done}
        </Banner>
      )}
      {error && (
        <Banner tone="error" compact className="rounded-lg">
          {error}
        </Banner>
      )}
    </section>
  );
}
