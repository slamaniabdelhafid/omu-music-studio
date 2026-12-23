import { cn } from "cn";
import type { ComponentProps } from "react";

/**
 * Text inputs, text areas and selects (D-134): one look in the shell and the Studio. `md` for
 * forms, `compact` for tool panels. Focus shows the global white ring; placeholders are n4,
 * the text n1, the border n5 brightening to n4 on hover.
 */
const base =
  "w-full min-w-0 border border-n4 bg-n8 text-n1 placeholder:text-n3 transition-colors duration-(--duration-fast) hover:border-n3 disabled:cursor-not-allowed disabled:opacity-50";
const sizes = { md: "h-11 rounded-lg px-4 text-body", compact: "h-8 rounded-md px-2.5 text-ui" } as const;

export function Input({ size = "md", className, ...props }: Omit<ComponentProps<"input">, "size"> & { size?: keyof typeof sizes }) {
  // What you type takes its own direction: Arabic starts on the right, French on the left (D-185).
  return <input dir="auto" className={cn(base, sizes[size], className)} {...props} />;
}

export function Textarea({ size = "md", className, ...props }: ComponentProps<"textarea"> & { size?: keyof typeof sizes }) {
  return <textarea dir="auto" className={cn(base, "h-auto resize-y py-3", size === "md" ? "rounded-lg px-4 text-body" : "rounded-md px-2.5 py-2 text-ui", className)} {...props} />;
}

export function Select({ size = "md", className, ...props }: Omit<ComponentProps<"select">, "size"> & { size?: keyof typeof sizes }) {
  return <select className={cn(base, sizes[size], "cursor-pointer pr-8", className)} {...props} />;
}
