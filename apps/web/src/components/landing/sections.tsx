import Link from "next/link";
import { CREW } from "@/lib/crew";
import { LANDING_COPY } from "./copy";
import { Reveal } from "./reveal";

const S = LANDING_COPY.sections;

function Heading({ kicker, title, id }: { kicker: string; title: string; id: string }) {
  return (
    <div className="flex flex-col gap-3">
      <p className="text-[11px] font-medium tracking-[0.2em] text-white/80 uppercase">{kicker}</p>
      <h2 id={id} className="font-serif text-[clamp(2rem,3.4vw,3rem)] leading-[1.08] tracking-[-0.01em] text-white">
        {title}
      </h2>
    </div>
  );
}

/** The scroll sections under the hero (D-196): the real concept in plain words, revealed on scroll. */
export function Sections({ ctaHref }: { ctaHref: string }) {
  return (
    <div className="relative z-10 mx-auto flex w-full max-w-6xl flex-col gap-32 px-6 pb-32 md:gap-40">
      <section aria-labelledby="l-describe" className="grid items-start gap-10 md:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
        <Reveal>
          <Heading id="l-describe" kicker={S.describe.kicker} title={S.describe.title} />
        </Reveal>
        <Reveal delay={90}>
          <p className="max-w-[56ch] text-[17px] leading-relaxed text-white/80 md:pt-9">{S.describe.body}</p>
        </Reveal>
      </section>

      <section aria-labelledby="l-crew" className="flex flex-col gap-10">
        <Reveal className="flex flex-col gap-5 md:max-w-[60ch]">
          <Heading id="l-crew" kicker={S.crew.kicker} title={S.crew.title} />
          <p className="text-[17px] leading-relaxed text-white/80">{S.crew.body}</p>
        </Reveal>
        <ol className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {CREW.map((m, i) => (
            <li key={m.role}>
              <Reveal delay={i * 70} className="land-card flex h-full flex-col gap-2 rounded-2xl border border-white/10 bg-white/[0.03] p-6">
                <span className="num text-[12px] text-white/70">{String(i + 1).padStart(2, "0")}</span>
                <span className="text-[13px] font-semibold tracking-[0.14em] text-white uppercase">{m.role}</span>
                <span className="text-[15px] leading-relaxed text-white/80">{m.does}.</span>
              </Reveal>
            </li>
          ))}
        </ol>
      </section>

      <section aria-labelledby="l-studio" className="grid items-center gap-12 md:grid-cols-[minmax(0,6fr)_minmax(0,5fr)]">
        <Reveal className="flex flex-col gap-5">
          <Heading id="l-studio" kicker={S.studio.kicker} title={S.studio.title} />
          <p className="max-w-[56ch] text-[17px] leading-relaxed text-white/80">{S.studio.body}</p>
        </Reveal>
        <Reveal delay={90}>
          <figure className="flex flex-col gap-3">
            {/* A drawing of tracks, not a screenshot and not real data. */}
            <div aria-hidden className="flex flex-col gap-2 rounded-2xl border border-white/10 bg-white/[0.03] p-5">
              {[
                [6, 30, 22, 30],
                [0, 18, 40, 30],
                [12, 50, 8, 18],
                [0, 72, 0, 20],
              ].map((row, r) => (
                <div key={r} className="flex h-9 items-center gap-1.5 rounded-md bg-white/[0.03] px-1.5">
                  {row.map((w, c) =>
                    c % 2 === 0 ? (
                      <span key={c} style={{ width: `${w}%` }} />
                    ) : (
                      <span key={c} style={{ width: `${w}%` }} className="land-clip h-6 rounded-[5px] border border-white/15 bg-white/[0.07]" />
                    ),
                  )}
                </div>
              ))}
            </div>
            <figcaption className="text-[12px] text-white/70">Illustration</figcaption>
          </figure>
        </Reveal>
      </section>

      <section aria-labelledby="l-honest" className="grid items-start gap-10 md:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
        <Reveal>
          <Heading id="l-honest" kicker={S.honest.kicker} title={S.honest.title} />
        </Reveal>
        <Reveal delay={90} className="flex flex-col gap-5 md:pt-9">
          <p className="max-w-[56ch] text-[17px] leading-relaxed text-white/80">{S.honest.body}</p>
          <ul aria-label="Labels a song can carry" className="flex flex-wrap gap-2">
            {["Music: AI-generated", "AI-assisted mix"].map((t) => (
              <li key={t} className="rounded-full border border-white/20 px-3 py-1 text-[13px] text-white">
                {t}
              </li>
            ))}
          </ul>
          <p className="max-w-[56ch] rounded-xl border border-white/10 bg-white/[0.03] px-4 py-3 text-[15px] leading-relaxed text-white/80">
            {S.honest.voice}
          </p>
        </Reveal>
      </section>

      <section aria-labelledby="l-closing" className="flex flex-col items-center gap-8 text-center">
        <Reveal className="flex flex-col items-center gap-8">
          <h2 id="l-closing" className="font-serif text-[clamp(2.25rem,4vw,3.5rem)] leading-[1.05] text-white">
            {S.closing}
          </h2>
          <Link
            href={ctaHref}
            className="land-cta inline-flex min-h-11 items-center rounded-full border border-white/20 bg-white/[0.04] px-10 py-3 text-[14px] font-medium text-white backdrop-blur-sm"
          >
            {LANDING_COPY.cta}
          </Link>
        </Reveal>
      </section>
    </div>
  );
}
