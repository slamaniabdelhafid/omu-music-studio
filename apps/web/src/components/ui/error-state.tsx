"use client";

import { ArrowClockwise, WarningCircle } from "@phosphor-icons/react";
import Link from "next/link";
import type { ReactNode } from "react";
import { buttonVariants } from "./button";

/**
 * The one way OMU shows that a screen failed (D-131, D-134): what happened in plain words, what
 * is safe, Try again, and a way back. It sits in the same frame as every page title.
 */
export function ErrorState({
  title,
  message,
  detail,
  onRetry,
  back,
  children,
}: {
  title: string;
  message: ReactNode;
  /** The technical message, shown small for a bug report. */
  detail?: string;
  onRetry?: () => void;
  back?: { href: string; label: string };
  children?: ReactNode;
}) {
  return (
    <div role="alert" className="flex w-full max-w-[44rem] flex-col items-start gap-4 px-10 pt-8 pb-16">
      <WarningCircle aria-hidden size={28} className="text-alert" weight="duotone" />
      <h1 className="font-serif text-title font-normal text-n1">{title}</h1>
      <div className="text-body text-n2">{message}</div>
      {children}
      <div className="flex flex-wrap gap-2 pt-1">
        {onRetry && (
          <button type="button" onClick={onRetry} className={buttonVariants({ variant: "primary", size: "md" })}>
            <ArrowClockwise aria-hidden /> Try again
          </button>
        )}
        {back && (
          <Link href={back.href} className={buttonVariants({ variant: "outline", size: "md" })}>
            {back.label}
          </Link>
        )}
      </div>
      {detail && <p className="max-w-full text-caption break-words text-n3">Details: {detail}</p>}
    </div>
  );
}
