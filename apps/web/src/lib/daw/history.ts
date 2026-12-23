/**
 * Undo/redo for the Studio (D-118): a stack of whole documents. Documents are immutable and share
 * unchanged parts, so a step costs little. A continuous gesture (dragging a fader, moving a clip)
 * passes the same `group` key and becomes one step.
 */

export type History<T> = { past: T[]; present: T; future: T[]; group: string | null };

export const LIMIT = 200;

export function start<T>(present: T): History<T> {
  return { past: [], present, future: [], group: null };
}

export function push<T>(h: History<T>, next: T, group: string | null = null): History<T> {
  if (next === h.present) return h;
  if (group !== null && group === h.group) return { ...h, present: next }; // same gesture: one step
  return { past: [...h.past, h.present].slice(-LIMIT), present: next, future: [], group };
}

/** Close the current gesture, so the next change starts a new step. */
export function seal<T>(h: History<T>): History<T> {
  return h.group === null ? h : { ...h, group: null };
}

export function undo<T>(h: History<T>): History<T> {
  if (!h.past.length) return h;
  return { past: h.past.slice(0, -1), present: h.past[h.past.length - 1], future: [h.present, ...h.future], group: null };
}

export function redo<T>(h: History<T>): History<T> {
  if (!h.future.length) return h;
  return { past: [...h.past, h.present], present: h.future[0], future: h.future.slice(1), group: null };
}

/** Replace the present without a new step (e.g. after the server stored processed audio). */
export function replace<T>(h: History<T>, present: T): History<T> {
  return { ...h, present };
}
