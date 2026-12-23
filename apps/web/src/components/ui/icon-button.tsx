"use client";

import type { ComponentProps, ReactNode } from "react";
import { Button } from "./button";

/**
 * A button that is only an icon (D-134). It always has a name for screen readers and a tooltip
 * for the mouse, the same words in both (`label`), and an optional shortcut shown in the tooltip.
 */
export function IconButton({
  label,
  shortcut,
  children,
  variant = "tool",
  size = "icon-sm",
  ...props
}: Omit<ComponentProps<typeof Button>, "aria-label" | "title"> & { label: string; shortcut?: string; children: ReactNode }) {
  return (
    <Button variant={variant} size={size} aria-label={label} title={shortcut ? `${label} (${shortcut})` : label} {...props}>
      {children}
    </Button>
  );
}
