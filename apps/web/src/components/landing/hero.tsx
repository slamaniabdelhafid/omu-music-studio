import Link from "next/link";
import type { CSSProperties } from "react";
import { LANDING_WAITLIST } from "@/lib/modes";
import { LANDING_COPY } from "./copy";
import { WaitlistCta } from "./waitlist-cta";

// Staggered load-in (D-196): CSS only (globals.css, .land-in), 110 ms apart; none with reduced motion.
const step = (i: number) => ({ "--i": i }) as CSSProperties;

/**
 * Landing hero (owner's spec): tagline, serif gradient heading, CTA, demo link. The CTA opens the
 * studio (`ctaHref`, decided on the server from the auth mode); with the waitlist flag on it is
 * the email-capture form instead (no backend, D-046).
 */
export function Hero({ ctaHref }: { ctaHref: string }) {
  const demo = LANDING_COPY.demo;
  return (
    <section className="relative flex min-h-[calc(100dvh-6rem)] flex-col items-center justify-center px-6 pb-16">
      <div className="relative z-10 mx-auto flex w-full max-w-5xl flex-col items-center justify-center gap-12 text-center">
        <div className="flex flex-col items-center">
          <p style={step(1)} className="land-in mb-4 text-[10px] font-medium tracking-[0.2em] text-white/80 uppercase md:text-[11px]">
            {LANDING_COPY.tagline}
          </p>
          <h1
            style={{ ...step(2), fontFamily: "var(--font-instrument-serif), 'Instrument Serif', serif" }}
            className="land-in mb-6 max-w-4xl bg-gradient-to-b from-white via-white/95 to-white/75 bg-clip-text text-4xl leading-[1.1] font-medium tracking-[-0.01em] text-transparent md:text-[64px]"
          >
            {LANDING_COPY.heading[0]}
            <br className="hidden md:block" /> {LANDING_COPY.heading[1]}
          </h1>
          <div style={step(3)} className="land-in mt-2 min-h-[50px]">
            {LANDING_WAITLIST ? (
              <WaitlistCta />
            ) : (
              <Link
                href={ctaHref}
                className="land-cta inline-flex min-h-11 items-center rounded-full border border-white/20 bg-white/[0.04] px-10 py-3 text-[14px] font-medium text-white backdrop-blur-sm"
              >
                {LANDING_COPY.cta}
              </Link>
            )}
          </div>
        </div>
        {demo.href && (
          <div style={step(4)} className="land-in">
            <Link href={demo.href} className="text-[13px] font-medium tracking-wide text-white/80 transition-colors duration-300 hover:text-white">
              {demo.label}
            </Link>
          </div>
        )}
      </div>
    </section>
  );
}
