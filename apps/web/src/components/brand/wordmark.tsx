import { cn } from "cn";

/**
 * The OMU wordmark (D-046; replaces the Union Card roundel badge): the name set in Instrument
 * Serif. Decorative wherever the name is also written out nearby; pass `label` otherwise.
 */
export function Wordmark({ className, label }: { className?: string; label?: string }) {
  return (
    <span
      className={cn("font-serif leading-none tracking-[-0.01em] text-n1", className)}
      aria-hidden={label ? undefined : true}
      aria-label={label}
      role={label ? "img" : undefined}
    >
      OMU
    </span>
  );
}
