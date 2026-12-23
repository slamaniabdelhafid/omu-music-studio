"use client";

import { Globe } from "@phosphor-icons/react";
import Link from "next/link";
import { LOCAL_AUTH } from "@/lib/modes";
import { LANDING_COPY } from "./copy";

/**
 * Landing navbar (owner's spec). Clerk auth: "Sign Up" and "Login" go to the Clerk pages.
 * Local auth has no sign-in (D-041), so a single "Open the studio" glass button goes to /create.
 */
export function Navbar() {
  const links = LANDING_COPY.nav.filter((l) => l.href !== null);
  return (
    // Enters first in the staggered load-in (D-196, CSS only).
    <nav aria-label="Main" className="land-in relative z-20 w-full px-6 py-6">
      <div className="liquid-glass mx-auto flex max-w-5xl items-center justify-between rounded-full px-6 py-3">
        <div className="flex items-center gap-8">
          <Link href="/" className="flex items-center gap-2">
            <Globe aria-hidden className="h-6 w-6 text-white" />
            <span className="text-lg font-semibold text-white">{LANDING_COPY.logo}</span>
          </Link>
          {links.length > 0 && (
            <ul className="hidden items-center gap-8 text-sm font-medium text-white/80 md:flex">
              {links.map((l) => (
                <li key={l.label}>
                  <Link href={l.href!} className="inline-flex min-h-6 items-center transition-colors duration-300 hover:text-white">
                    {l.label}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="flex items-center gap-4">
          {LOCAL_AUTH ? (
            <Link
              href="/create"
              className="liquid-glass cursor-pointer rounded-full px-6 py-2 text-sm font-medium text-white transition-opacity hover:opacity-90"
            >
              {LANDING_COPY.openStudio}
            </Link>
          ) : (
            <>
              <Link
                href="/sign-up"
                className="cursor-pointer text-sm font-medium text-white transition-colors hover:text-white/80"
              >
                {LANDING_COPY.signUp}
              </Link>
              <Link
                href="/sign-in"
                className="liquid-glass cursor-pointer rounded-full px-6 py-2 text-sm font-medium text-white transition-opacity hover:opacity-90"
              >
                {LANDING_COPY.login}
              </Link>
            </>
          )}
        </div>
      </div>
    </nav>
  );
}
