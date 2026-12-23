import { cn } from "cn";
import type { ReactNode } from "react";

/**
 * Empty and loading states (D-134).
 * - EmptyState: one line of what is missing, one sentence of why it helps, one action.
 * - Skeleton: the shape of what is coming, with a soft sheen (still under reduced motion).
 */
export function EmptyState({ title, children, action, className }: { title: string; children?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-start gap-2 rounded-lg border border-dashed border-n5 px-6 py-8", className)}>
      <p className="text-heading font-semibold text-n1">{title}</p>
      {children && <div className="max-w-[40rem] text-ui text-n3">{children}</div>}
      {action && <div className="pt-2">{action}</div>}
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <span aria-hidden className={cn("daw-skeleton block rounded-md", className)} />;
}
