"use client";

import { Lightbulb, X } from "@phosphor-icons/react";
import { useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { GUIDE_URL } from "./toolbar";

/** First-time help and the shortcuts panel (D-135). */

const HINT_KEY = "omu.studio.hint.v1";
const noop = () => () => {};

function hintSeen(): boolean {
  try {
    return localStorage.getItem(HINT_KEY) === "seen";
  } catch {
    return false; // no storage (a private window): show it; dismissing still hides it this time
  }
}

/** A short "how it works", shown until it is dismissed once (remembered in this browser). */
export function StudioHint({ onShortcuts }: { onShortcuts: () => void }) {
  const seen = useSyncExternalStore(noop, hintSeen, () => true);
  const [closed, setClosed] = useState(false);
  if (seen || closed) return null;
  const close = () => {
    setClosed(true);
    try {
      localStorage.setItem(HINT_KEY, "seen");
    } catch {
      /* fine */
    }
  };
  return (
    <div role="note" data-testid="studio-hint" className="flex shrink-0 items-start gap-3 border-b border-n6 bg-surface-1 px-4 py-2 text-small text-n2 max-sm:max-h-24 max-sm:overflow-y-auto">
      <Lightbulb aria-hidden size={16} weight="fill" className="mt-0.5 shrink-0 text-warn" />
      <p className="min-w-0 flex-1">
        <span className="font-semibold text-n1">How it works: </span>
        Space plays and pauses. Click the ruler to jump, drag on it to loop. Drag a clip to move it, its edges to trim; right-click it for split, fades and vocal processing. The red Record button opens recording. Every change saves itself; Ctrl+Z undoes.{" "}
        <button type="button" className="relative font-semibold text-n1 underline underline-offset-2 after:absolute after:inset-x-0 after:-inset-y-1" onClick={onShortcuts}>
          All shortcuts (?)
        </button>
      </p>
      <Button variant="tool" size="icon-sm" aria-label="Dismiss the tips" title="Dismiss the tips" onClick={close}>
        <X aria-hidden />
      </Button>
    </div>
  );
}

const SHORTCUTS: [string, string][] = [
  ["Space", "Play / pause (during a take: stop it). Enter presses the focused button"],
  ["Home / End", "Playhead to the start / the end"],
  ["Tab to the ruler, then ← →", "Move the playhead by a grid step (Shift: a bar); Page Up/Down scroll"],
  ["L", "Loop: two bars from the playhead, or loop on/off"],
  ["- / =", "Zoom out / in"],
  ["S", "Split the selected clips (or the selected track) at the playhead"],
  ["Delete", "Delete the selected clips"],
  ["Ctrl+C / Ctrl+X / Ctrl+V", "Copy / cut / paste clips (paste at the playhead)"],
  ["Ctrl+D", "Duplicate the selected clips"],
  ["Ctrl+Z / Ctrl+Y", "Undo / redo (Ctrl+Shift+Z redoes too)"],
  ["Ctrl+S", "Save now (it also saves by itself)"],
  ["Tab, then ← →", "Select a clip, then move it by a grid step (Shift: a bar)"],
  ["↑ ↓ on a clip", "Move the clip to the track above or below"],
  ["Enter on a clip", "Open its menu"],
  ["Alt while dragging", "Place freely, off the grid"],
  ["Ctrl + wheel", "Zoom the timeline"],
  ["Shift + wheel", "Scroll through time"],
  ["?", "This list"],
];

export function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Keyboard shortcuts" onClose={onClose} width="34rem">
      <dl data-testid="shortcuts" className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
        {SHORTCUTS.map(([k, what]) => (
          <div key={k} className="contents">
            <dt>
              <kbd className="rounded-sm border border-n5 bg-n7 px-1.5 py-0.5 text-caption font-semibold text-n1 tabular-nums">{k}</kbd>
            </dt>
            <dd className="text-ui text-n2">{what}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-4 text-caption text-n3">
        Shortcuts don’t act while you type in a field. Everything about the Studio, step by step:{" "}
        <a href={GUIDE_URL} target="_blank" rel="noopener" className="font-semibold text-n1 underline underline-offset-2">
          the user guide (PDF)
        </a>
        .
      </p>
    </Dialog>
  );
}
