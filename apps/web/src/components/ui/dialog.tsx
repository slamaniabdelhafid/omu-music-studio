"use client";

import { X } from "@phosphor-icons/react";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { Button } from "./button";

/**
 * A dialog (D-134): the native <dialog> element opened as a modal, so the browser keeps focus
 * inside it, Escape closes it and the page behind is inert. Focus returns to what opened it.
 * ConfirmDialog asks one yes/no question; it replaces window.confirm.
 */
export function Dialog({
  title,
  onClose,
  children,
  footer,
  width = "30rem",
  initialFocus,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  width?: string;
  /** A CSS selector inside the dialog to focus first (otherwise the browser picks the first control). */
  initialFocus?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const d = ref.current;
    const opener = document.activeElement as HTMLElement | null;
    if (d && !d.open) d.showModal();
    // autoFocus fires before showModal(), so the first control would win: focus the chosen one now.
    if (d && initialFocus) d.querySelector<HTMLElement>(initialFocus)?.focus();
    return () => {
      d?.close();
      // Back to what opened it; if that is gone (a menu item), to the main content instead of nowhere.
      if (opener && opener.isConnected) opener.focus();
      else {
        const home = document.querySelector<HTMLElement>("[data-testid='studio']") ?? document.querySelector<HTMLElement>("main");
        if (home && !home.hasAttribute("tabindex")) home.setAttribute("tabindex", "-1");
        home?.focus();
      }
    };
  }, [initialFocus]);
  return (
    <dialog
      ref={ref}
      aria-labelledby={id}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose(); // a click on the backdrop
      }}
      className="m-auto rounded-xl border border-n5 bg-surface-3 p-0 text-n1 shadow-[0_24px_64px_rgb(0_0_0/0.6)] backdrop:bg-black/60"
      style={{ width: `min(${width}, calc(100vw - 2rem))` }}
    >
      <div className="flex items-center justify-between gap-4 border-b border-n6 px-5 py-4">
        <h2 id={id} className="text-heading font-semibold">
          {title}
        </h2>
        <Button variant="tool" size="icon-sm" aria-label="Close" title="Close (Esc)" onClick={onClose}>
          <X aria-hidden />
        </Button>
      </div>
      <div className="px-5 py-4 text-ui text-n2">{children}</div>
      {footer && <div className="flex justify-end gap-2 border-t border-n6 px-5 py-3">{footer}</div>}
    </dialog>
  );
}

export function ConfirmDialog({ title, children, confirm, danger, onConfirm, onCancel }: { title: string; children: ReactNode; confirm: string; danger?: boolean; onConfirm: () => void; onCancel: () => void }) {
  return (
    <Dialog
      title={title}
      onClose={onCancel}
      initialFocus="[data-dialog-cancel]"
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={onCancel} data-dialog-cancel="">
            Cancel
          </Button>
          <Button variant={danger ? "danger" : "primary"} size="sm" onClick={onConfirm}>
            {confirm}
          </Button>
        </>
      }
    >
      {children}
    </Dialog>
  );
}
