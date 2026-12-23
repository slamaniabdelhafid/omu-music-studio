import { Info, Warning, WarningCircle } from "@phosphor-icons/react/dist/ssr";
import { cn } from "cn";
import type { ReactNode } from "react";

/**
 * A notice across a screen or panel (D-134): info, warning or error, an icon, the words, and
 * optional actions on the right. Errors are announced at once (role alert); the others politely.
 */
const tones = {
  info: { icon: Info, box: "border-n6 bg-n7 text-n2", mark: "text-n2" },
  warn: { icon: Warning, box: "border-warn/25 bg-warn/[0.07] text-n1", mark: "text-warn" },
  error: { icon: WarningCircle, box: "border-alert/30 bg-alert/[0.08] text-n1", mark: "text-alert" },
} as const;

export function Banner({ tone = "info", children, actions, className, compact }: { tone?: keyof typeof tones; children: ReactNode; actions?: ReactNode; className?: string; compact?: boolean }) {
  const t = tones[tone];
  const Icon = t.icon;
  return (
    <div role={tone === "error" ? "alert" : "status"} className={cn("flex items-center gap-3 border", compact ? "px-4 py-2 text-small" : "rounded-lg px-4 py-3 text-ui", t.box, className)}>
      <Icon aria-hidden size={16} weight="fill" className={cn("shrink-0", t.mark)} />
      <div className="min-w-0 flex-1">{children}</div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  );
}
