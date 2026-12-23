import { cn } from "cn";
import type { ReactNode } from "react";

/**
 * One page frame for every screen in the app (D-134; audit V-29): content starts at the same x
 * and y everywhere (40 px in from the rail, 32 px down), and the title, subtitle and actions sit
 * in one header whose actions stay together on the right. Width rule (D-194): the frame fills
 * the space beside the rail up to 104rem (about 1580 px of content inside its padding), left-aligned; running text keeps
 * its own reading width (max-w-prose / 60ch) inside it.
 */
export function PageShell({ children, className, wide }: { children: ReactNode; className?: string; wide?: boolean }) {
  return <div className={cn("w-full px-4 pt-6 pb-16 sm:px-6 sm:pt-8 lg:px-10", wide ? "max-w-[120rem]" : "max-w-[104rem]", className)}>{children}</div>;
}

export function PageHeader({ title, subtitle, back, actions }: { title: ReactNode; subtitle?: ReactNode; back?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="mb-8 flex flex-col gap-3">
      {back}
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
        <div className="flex min-w-0 flex-col gap-2">
          <h1 className="font-serif text-display font-normal tracking-[-0.01em] text-n1 max-sm:text-[2.125rem]">{title}</h1>
          {subtitle && <div className="text-ui text-n3">{subtitle}</div>}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
    </header>
  );
}
