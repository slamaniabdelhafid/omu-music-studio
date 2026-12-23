"use client";

import { useEffect, useRef } from "react";

export type MenuItem = { label: string; onSelect: () => void; disabled?: boolean; hint?: string; danger?: boolean; separator?: boolean };

/** A right-click menu at the pointer; Escape or a click elsewhere closes it. */
export function ContextMenu({ x, y, items, onClose, label = "Clip actions" }: { x: number; y: number; items: MenuItem[]; onClose: () => void; label?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    return () => {
      // Back to what opened it (a clip, a track menu button); not lost to the page.
      if (opener && opener.isConnected && opener !== document.body) opener.focus();
    };
  }, []);
  useEffect(() => {
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent && e.key !== "Escape") return;
      if (e instanceof PointerEvent && ref.current?.contains(e.target as Node)) return;
      onClose();
    };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", close);
    ref.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus();
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", close);
    };
  }, [onClose]);
  const left = Math.min(x, (typeof window === "undefined" ? 1600 : window.innerWidth) - 260);
  const top = Math.min(y, (typeof window === "undefined" ? 900 : window.innerHeight) - items.length * 31 - 16);
  return (
    <div
      ref={ref}
      onKeyDown={(e) => {
        if (e.key === "Tab") {
          onClose(); // leaving the menu closes it
          return;
        }
        if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
        e.preventDefault();
        const items = [...(ref.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [])];
        const i = items.indexOf(document.activeElement as HTMLButtonElement);
        const next = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : (i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items[next]?.focus();
      }}
      role="menu" aria-label={label} data-testid="context-menu" className="fixed z-50 w-60 rounded-md border border-n5 bg-surface-3 py-1 text-ui shadow-[0_8px_24px_rgb(0_0_0/0.5)]" style={{ left, top: Math.max(8, top) }}>
      {items.map((it) =>
        it.separator ? (
          <div key={it.label} role="separator" className="my-1 border-t border-n6" />
        ) : (
          <button
            key={it.label}
            type="button"
            role="menuitem"
            disabled={it.disabled}
            className={`flex min-h-8 w-full items-center justify-between px-3 py-1.5 text-left hover:bg-n6 focus-visible:bg-n6 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-white disabled:opacity-40 ${it.danger ? "text-alert" : "text-n1"}`}
            onClick={() => {
              onClose();
              it.onSelect();
            }}
          >
            <span>{it.label}</span>
            {it.hint && <span className="text-caption text-n3">{it.hint}</span>}
          </button>
        ),
      )}
    </div>
  );
}
