import Link from "next/link";
import type { ReactNode } from "react";
import { Wordmark } from "@/components/brand/wordmark";
import { Ambient } from "@/components/landing/ambient";
import { CrewStamps } from "@/components/song/crew-stamps";
import { CREW } from "@/lib/crew";
import { PERSONAL_MODE } from "@/lib/modes";

const ALL_STAMPED = Object.fromEntries(CREW.map((m) => [m.role, "stamped"])) as Parameters<typeof CrewStamps>[0]["states"];

/**
 * Shared sign-in / sign-up frame (Clerk auth only; local auth has no sign-in). The landing's
 * drifting glow runs behind it (D-196; it replaced the third-party video, which now answers 403); the promise and the
 * crew sit on the left, Clerk's form in a liquid-glass panel on the right. Clerk's form title is
 * the page's h1; the promise is a lead.
 */
export function AuthFrame({ headline, children }: { headline: ReactNode; children: ReactNode }) {
  return (
    <main className="relative min-h-dvh overflow-hidden bg-black selection:bg-white selection:text-black">
      <Ambient fixed={false} />
      <div className="relative z-10 grid min-h-dvh grid-cols-[minmax(0,1.15fr)_minmax(440px,1fr)] items-center gap-10 px-[clamp(1rem,5vw,5.5rem)] py-12 max-lg:grid-cols-1">
        <section className="flex max-w-[34rem] flex-col gap-9">
          <Link href="/" aria-label="OMU home" className="self-start rounded-md">
            <Wordmark className="text-title" />
          </Link>
          <div className="flex flex-col gap-4">
            <p className="font-serif text-display tracking-[-0.01em] text-white">
              {headline}
            </p>
            <p className="max-w-[44ch] text-body leading-relaxed text-white/80">
              Describe the song you hear. Your crew produces, mixes and masters it.
            </p>
          </div>
          <figure className="flex flex-col gap-3">
            <figcaption className="flex items-baseline justify-between gap-4 text-ui">
              <span className="font-medium text-white">Your crew</span>
              <span className="text-caption text-white/70">Illustration</span>
            </figcaption>
            <CrewStamps states={ALL_STAMPED} />
          </figure>
          {!PERSONAL_MODE && (
            <p className="text-ui text-white/80">
              <span className="font-medium text-white">Start with 15 free credits.</span> No card needed. A new song
              costs 5.
            </p>
          )}
        </section>
        <section className="flex justify-center">{children}</section>
      </div>
    </main>
  );
}
