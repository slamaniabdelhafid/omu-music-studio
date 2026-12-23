"use client";

import { CaretDown } from "@phosphor-icons/react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { cn } from "cn";
import { usePlayer, type Track } from "@/components/player/player-provider";
import { AudioPlayer } from "@/components/song/audio-player";
import { DownloadLink } from "@/components/song/download-link";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import type { Schemas } from "@/lib/api/client";
import { reviseError, score, SCORE_LABELS, takeNumber } from "@/lib/revise";
import { PERSONAL_MODE } from "@/lib/modes";

type Take = Schemas["CandidateOut"];
type Reason = Schemas["SelectionReason"];

const WHY_IN_THIS: Record<Reason, string> = {
  top_score: "The critic picked it.",
  user_choice: "You picked it.",
  next_best: "Swapped in as the critic’s next favourite.",
};

/**
 * The takes behind a version. One player with a take switch: switching keeps the playhead, so
 * you hear the same moment in each take. Each take shows the critic's sentence and an overall
 * score stamped in ink (denser ink, higher score); the sub-scores open under "Why".
 * On the latest version any other take can be used instead (a cheap revision).
 */
export function Takes({
  takes,
  ranking,
  selectedIndex,
  reason,
  versionNumber,
  swap,
  songTitle,
}: {
  takes: Take[];
  ranking: number[];
  selectedIndex: number | null;
  reason: Reason | null;
  versionNumber: number;
  /** Present when takes can be switched: price, balance, and the action. */
  swap: { cost: number; credits: number | undefined; onUse: (index: number) => Promise<unknown> } | { blockedBecause: string };
  songTitle: string;
}) {
  const player = usePlayer();
  const order = new Map(ranking.map((idx, i) => [idx, i]));
  const sorted = [...takes].sort((a, b) => (order.get(a.index) ?? 99) - (order.get(b.index) ?? 99) || a.index - b.index);
  const byNumber = useMemo(() => [...takes].sort((a, b) => a.index - b.index), [takes]);
  const best = ranking[0];
  const track = (t: Take): Track | null =>
    t.audio_url ? { id: `take-${t.id}`, src: t.audio_url, label: `${songTitle}, take ${takeNumber(t.index)}` } : null;

  // The take in the player: whichever take is playing, else the one chosen, else this version's.
  const playingTake = takes.find((t) => player.isCurrent(`take-${t.id}`));
  const [chosen, setChosen] = useState<number | null>(null);
  const active =
    playingTake ?? takes.find((t) => t.index === chosen) ?? takes.find((t) => t.index === selectedIndex) ?? byNumber[0];

  const [pending, setPending] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const usable = "onUse" in swap ? swap : null;
  const short = !PERSONAL_MODE && !!usable && usable.credits !== undefined && usable.credits < usable.cost;
  const credits = (n: number) => `${n} credit${n === 1 ? "" : "s"}`;

  function listen(t: Take) {
    setChosen(t.index);
    const next = track(t);
    if (!next || !playingTake || t.id === playingTake.id) return;
    // Keep the playhead (and play/pause state) when switching takes.
    player.load(next, player.time, player.playing);
  }

  // Number keys put a take in the player from anywhere on the page, except while typing.
  const listenRef = useRef(listen);
  useEffect(() => {
    listenRef.current = listen;
  });
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const el = e.target instanceof Element ? e.target : null;
      if (el?.closest("input, textarea, select, [contenteditable]")) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = byNumber.find((x) => String(takeNumber(x.index)) === e.key);
      if (t) {
        e.preventDefault();
        listenRef.current(t);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [byNumber]);

  async function use(index: number) {
    if (!usable) return;
    setPending(index);
    setError(null);
    try {
      await usable.onUse(index);
    } catch (err) {
      setError(reviseError(err, usable.cost));
    } finally {
      setPending(null);
    }
  }

  const activeTrack = active ? track(active) : null;

  return (
    <section aria-labelledby="takes-heading" className="flex flex-col gap-4">
      <header className="flex flex-col gap-1">
        <h2 id="takes-heading" className="text-heading font-semibold text-n1">
          Takes in version {versionNumber}
        </h2>
        <p className="max-w-[62ch] text-ui text-n3">
          The session crew recorded {takes.length} {takes.length === 1 ? "take" : "takes"} and the critic scored each one
          against your brief. These are raw takes, before mixing.
        </p>
      </header>

      {activeTrack && (
        <div className="flex flex-col gap-3 rounded-3xl border border-n6 bg-white/[0.02] px-5 py-4">
          {takes.length > 1 && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <div role="group" aria-label="Listen to take" className="flex items-center gap-1">
                {byNumber.map((t) => (
                  <Button
                    key={t.id}
                    variant="tool"
                    size="sm"
                    onClick={() => listen(t)}
                    aria-pressed={t.id === active.id}
                    className="rounded-full px-3.5"
                  >
                    Take {takeNumber(t.index)}
                  </Button>
                ))}
              </div>
              <p className="text-caption text-n3">Switch while it plays to hear the same moment. Keys 1–{takes.length} work too.</p>
            </div>
          )}
          <AudioPlayer track={activeTrack} duration={active.duration_s} />
          <DownloadLink src={activeTrack.src} name={activeTrack.label} className="self-start" />
        </div>
      )}

      <ol className="flex flex-col border-t border-n7">
        {sorted.map((take) => (
          <TakeRow
            key={take.id}
            take={take}
            listening={take.id === active?.id}
            inThis={take.index === selectedIndex}
            whyInThis={reason ? WHY_IN_THIS[reason] : null}
            best={take.index === best}
            onListen={() => listen(take)}
            action={
              take.audio_removed ? (
                <p className="text-caption text-n2">Audio removed in a storage cleanup</p>
              ) : usable && take.index !== selectedIndex ? (
                short ? (
                  <p className="text-caption text-n2">
                    Using this take needs {credits(usable.cost)}; you have {usable.credits}.{" "}
                    <Link href="/billing" className="text-n1 underline">
                      Get credits
                    </Link>
                  </p>
                ) : (
                  <Button size="sm" variant="secondary" onClick={() => void use(take.index)} disabled={pending !== null}>
                    {pending === take.index ? "Switching" : "Use this take"}
                    {!PERSONAL_MODE && (
                      <span className="tabular border-l border-n4 pl-2 font-normal">{credits(usable.cost)}</span>
                    )}
                  </Button>
                )
              ) : null
            }
          />
        ))}
      </ol>

      {"blockedBecause" in swap && takes.length > 1 && <p className="text-ui text-n3">{swap.blockedBecause}</p>}
      {error && (
        <Banner tone="error" compact className="rounded-lg">
          {error}
        </Banner>
      )}
    </section>
  );
}

/** Ink density for a 0-10 score: faint at 6 and below, solid at 9 and up (the figure stays full strength). */
function ink(n: number | null | undefined): number {
  if (n == null) return 0;
  return Math.max(0, Math.min(1, (n - 6) / 3));
}

function TakeRow({
  take,
  listening,
  inThis,
  whyInThis,
  best,
  onListen,
  action,
}: {
  take: Take;
  listening: boolean;
  inThis: boolean;
  whyInThis: string | null;
  best: boolean;
  onListen: () => void;
  action: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const n = takeNumber(take.index);
  const density = ink(take.overall_score);
  const shown = SCORE_LABELS.filter(([key]) => typeof take.scores[key] === "number");

  return (
    <li className="grid grid-cols-[4rem_minmax(0,1fr)] gap-x-5 border-b border-n7 py-4">
      {/* The critic's stamp: the overall score, inked heavier the higher it is. */}
      <span
        className="flex h-[52px] flex-col items-center justify-center rounded-2xl border-[1.5px] text-n1"
        style={{
          borderColor: `color-mix(in srgb, var(--color-n1) ${30 + density * 70}%, transparent)`,
          backgroundColor: `color-mix(in srgb, var(--color-n1) ${density * 20}%, transparent)`,
        }}
      >
        <span className="sr-only">Critic’s score</span>
        <span className="tabular text-heading leading-none font-semibold">{score(take.overall_score)}</span>
        <span className="mt-1 text-micro leading-none text-n2">of 10</span>
      </span>

      <div className="flex min-w-0 flex-col gap-2">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <button
            type="button"
            onClick={onListen}
            aria-label={`Take ${n}${listening ? ", in the player" : ", put in the player"}`}
            className={cn("font-semibold underline-offset-4 hover:underline", listening ? "text-n1 underline" : "text-n1")}
          >
            Take {n}
          </button>
          {inThis && (
            <span className="glass-pill label px-2 py-0.5 text-n1 ring-1 ring-white/30 ring-inset">
              In this version
            </span>
          )}
          {best && <span className="text-caption text-n2">Critic’s pick</span>}
          {inThis && !best && whyInThis && <span className="text-caption text-n3">{whyInThis}</span>}
        </div>
        {take.critique && <p className="max-w-[62ch] text-ui text-n2">{take.critique}</p>}
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
          {shown.length > 0 ? (
            <Button variant="ghost" size="xs" onClick={() => setOpen(!open)} aria-expanded={open} className="-ml-2 text-n2">
              Why {score(take.overall_score)}?
              <CaretDown aria-hidden className={cn("size-3", open && "rotate-180")} />
            </Button>
          ) : (
            <span />
          )}
          {action}
        </div>
        {open && (
          <dl className="grid grid-cols-[repeat(3,max-content)] gap-x-6 gap-y-1.5 max-[1279px]:grid-cols-[repeat(2,max-content)]">
            {shown.map(([key, label]) => (
              <div key={key} className="grid grid-cols-[6.5rem_auto] items-center text-caption">
                <dt className="text-n3">{label}</dt>
                <dd className="flex items-center gap-1.5">
                  <span aria-hidden className="h-1 w-10 overflow-hidden rounded-full bg-n6">
                    <span className="block h-full bg-n2" style={{ width: `${(take.scores[key] / 10) * 100}%` }} />
                  </span>
                  <span className="tabular text-n2">{score(take.scores[key])}</span>
                </dd>
              </div>
            ))}
          </dl>
        )}
      </div>
    </li>
  );
}
