"use client";

import { ArrowRight, CircleNotch } from "@phosphor-icons/react";
import Link from "next/link";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { cn } from "cn";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/field";
import type { Schemas } from "@/lib/api/client";
import { relativeTime } from "@/lib/format";
import { changeLabel, REVISION_PLAN, reviseError, tidyCrewNote } from "@/lib/revise";
import { PERSONAL_MODE } from "@/lib/modes";

type Song = Schemas["SongOut"];
type Quote = Schemas["RegenerationQuoteOut"];

type Entry =
  | { kind: "message"; at: string; message: Song["messages"][number] }
  | { kind: "version"; at: string; version: Song["versions"][number] };

/**
 * Requests, crew notes and versions in the order they happened. Never by timestamp (D-045):
 * messages follow the API's database sequence (`seq`), and each version sits right after the
 * last message of the run that made it (the crew's "ready" note, written in the same
 * transaction as the version). A version with no such message goes at the end, by number.
 */
export function timeline(song: Pick<Song, "messages" | "versions">): Entry[] {
  const messages = [...song.messages].sort((a, b) => a.seq - b.seq);
  const versions = [...song.versions].sort((a, b) => a.version_number - b.version_number);
  const lastMessageOf = new Map<string, number>();
  messages.forEach((m, i) => {
    if (m.generation_id) lastMessageOf.set(m.generation_id, i);
  });
  const after = new Map<number, Song["versions"]>();
  const unanchored: Song["versions"] = [];
  for (const v of versions) {
    const i = lastMessageOf.get(v.generation_id);
    if (i === undefined) unanchored.push(v);
    else after.set(i, [...(after.get(i) ?? []), v]);
  }
  const entries: Entry[] = [];
  messages.forEach((m, i) => {
    entries.push({ kind: "message", at: m.created_at, message: m });
    for (const v of after.get(i) ?? []) entries.push({ kind: "version", at: v.created_at, version: v });
  });
  for (const v of unanchored) entries.push({ kind: "version", at: v.created_at, version: v });
  return entries;
}

/**
 * The session: what you asked for, what the crew said, and each version as a marker you can
 * open, with "Ask for a change" pinned at the bottom. A change is quoted first (free) so the
 * price and who picks it up are on screen before anything is charged.
 */
export function Session({
  song,
  selectedVersionId,
  onSelectVersion,
  busy,
  credits,
  onQuote,
  onRevise,
}: {
  song: Song;
  selectedVersionId: string | null;
  onSelectVersion: (id: string) => void;
  /** The crew is working on this song (a new version is on its way). */
  busy: boolean;
  credits: number | undefined;
  onQuote: (instruction: string) => Promise<Quote>;
  onRevise: (instruction: string, quote: Quote) => Promise<unknown>;
}) {
  const entries = timeline(song);
  const log = useRef<HTMLOListElement>(null);
  const nextNumber = (song.versions.at(-1)?.version_number ?? 0) + 1;

  // Keep the newest entry in view as the session grows.
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [entries.length, busy]);

  return (
    <section aria-labelledby="session-heading" className="flex min-h-0 flex-1 flex-col">
      <h2 id="session-heading" className="px-6 pt-8 pb-1 text-heading font-semibold text-n1">
        Session
      </h2>
      {/* New entries are read out as they arrive; the top edge fades so cut-off lines read as scrolled. */}
      <ol
        ref={log}
        aria-label="Session history"
        aria-live="polite"
        aria-relevant="additions"
        className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-6 pt-3 pb-6 [mask-image:linear-gradient(to_bottom,transparent,black_20px)]"
      >
        {entries.map((e) =>
          e.kind === "message" ? (
            <Message key={e.message.id} message={e.message} />
          ) : (
            <li key={e.version.id}>
              <button
                type="button"
                onClick={() => onSelectVersion(e.version.id)}
                aria-current={e.version.id === selectedVersionId ? "true" : undefined}
                className={cn(
                  "group flex w-full items-center gap-3 rounded-2xl border px-3.5 py-2.5 text-left transition-[background-color,border-color] duration-150",
                  e.version.id === selectedVersionId ? "border-n2 bg-n7" : "border-n6 hover:border-n4 hover:bg-n8",
                )}
              >
                <span className="label whitespace-nowrap text-n1">
                  Version {e.version.version_number}
                </span>
                <span className="min-w-0 flex-1 truncate text-ui text-n2">{changeLabel(e.version)}</span>
                <time dateTime={e.version.created_at} suppressHydrationWarning className="shrink-0 text-caption text-n3">
                  {relativeTime(e.version.created_at)}
                </time>
              </button>
            </li>
          ),
        )}
        {busy && (
          <li className="flex items-center gap-2 text-ui text-n2">
            <CircleNotch aria-hidden className="size-4 motion-safe:animate-spin" />
            The crew is working on version {nextNumber}.
          </li>
        )}
      </ol>
      <Composer busy={busy} credits={credits} nextNumber={nextNumber} onQuote={onQuote} onRevise={onRevise} />
    </section>
  );
}

const LONG = 280;

function Message({ message }: { message: Song["messages"][number] }) {
  const [open, setOpen] = useState(false);
  const mine = message.role === "user";
  const text = mine ? message.content : tidyCrewNote(message.content);
  const long = text.length > LONG;
  return (
    <li className="flex flex-col gap-1">
      <span className={cn("label", mine && "text-n1")}>
        {mine ? "You" : "Crew"}
      </span>
      <p className={cn("text-ui whitespace-pre-line", mine ? "text-n1" : "text-n2", long && !open && "line-clamp-4")}>{text}</p>
      {long && (
        <Button variant="ghost" size="xs" onClick={() => setOpen(!open)} className="-ml-2 self-start text-n2 underline">
          {open ? "Show less" : "Show all"}
        </Button>
      )}
    </li>
  );
}

type Step = { at: "draft" } | { at: "quoting" } | { at: "quoted"; quote: Quote; for: string } | { at: "sending"; quote: Quote };

function Composer({
  busy,
  credits,
  nextNumber,
  onQuote,
  onRevise,
}: {
  busy: boolean;
  credits: number | undefined;
  nextNumber: number;
  onQuote: (instruction: string) => Promise<Quote>;
  onRevise: (instruction: string, quote: Quote) => Promise<unknown>;
}) {
  const id = useId();
  const [draft, setDraft] = useState("");
  const [step, setStep] = useState<Step>({ at: "draft" });
  const [error, setError] = useState<string | null>(null);
  const confirm = useRef<HTMLButtonElement>(null);
  const instruction = draft.trim();
  // Editing the request after a quote makes the quote stale: ask again.
  const quote = step.at === "quoted" && step.for === instruction ? step.quote : step.at === "sending" ? step.quote : null;
  const short = !PERSONAL_MODE && quote && credits !== undefined && credits < quote.credits;

  async function ask() {
    if (!instruction || busy || step.at === "quoting" || step.at === "sending") return;
    setError(null);
    setStep({ at: "quoting" });
    try {
      const q = await onQuote(instruction);
      setStep({ at: "quoted", quote: q, for: instruction });
      requestAnimationFrame(() => confirm.current?.focus());
    } catch (err) {
      setStep({ at: "draft" });
      setError(reviseError(err));
    }
  }

  async function send() {
    if (!quote || short) return;
    setError(null);
    setStep({ at: "sending", quote });
    try {
      await onRevise(instruction, quote);
      setDraft("");
      setStep({ at: "draft" });
    } catch (err) {
      setStep({ at: "quoted", quote, for: instruction });
      setError(reviseError(err, quote.credits));
    }
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      void ask();
    }
  }

  return (
    // A floating glass dock over the session (D-046: real glass only on floating elements).
    <div className="liquid-glass mx-4 mb-4 flex flex-col gap-3 rounded-3xl bg-white/[0.03] px-5 pt-4 pb-5">
      <label htmlFor={id} className="text-ui font-semibold text-n1">
        Ask for a change
      </label>
      <Textarea
        id={id}
        value={draft}
        onChange={(e) => setDraft(e.currentTarget.value)}
        onKeyDown={onKeyDown}
        rows={quote ? 2 : 3}
        maxLength={1000}
        disabled={step.at === "sending"}
        aria-describedby={quote ? undefined : `${id}-help`}
        placeholder="e.g. make the chorus bigger, slow the intro down, warmer vocal"
        className="resize-none rounded-2xl border-n4 bg-black/40 px-3.5 py-2.5 text-ui placeholder:text-n3 placeholder:italic"
      />

      {quote ? (
        <div className="flex flex-col gap-3 rounded-2xl border border-n5 bg-black/40 px-4 py-3">
          <p role="status" className="text-ui text-n1">{REVISION_PLAN[quote.entry_stage] ?? "The crew picks it up from there."}</p>
          {short ? (
            <p className="text-ui text-n2">
              This needs {quote.credits} credits and you have {credits}.{" "}
              <Link href="/billing" className="text-n1 underline">
                Get more credits
              </Link>
            </p>
          ) : (
            !PERSONAL_MODE &&
            credits !== undefined && (
              <p className="tabular text-caption text-n3">
                You have {credits} credits; {credits - quote.credits} after this.
              </p>
            )
          )}
          <div className="flex items-center gap-2">
            <Button ref={confirm} onClick={() => void send()} disabled={!!short || step.at === "sending" || busy}>
              {step.at === "sending" ? "Sending" : `Make version ${nextNumber}`}
              {!PERSONAL_MODE && (
                <span className="tabular border-l border-current/35 pl-2.5 font-normal">
                  {quote.credits} credit{quote.credits === 1 ? "" : "s"}
                </span>
              )}
            </Button>
            <Button variant="ghost" onClick={() => setStep({ at: "draft" })} disabled={step.at === "sending"}>
              Not now
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex items-center justify-between gap-3">
          <p id={`${id}-help`} className="text-caption text-n2">
            {busy
              ? "You can ask once this version is done."
              : PERSONAL_MODE
                ? "You’ll see what the crew will do first. Ctrl+Enter asks."
                : "You’ll see what the crew will do and the cost first. Asking is free. Ctrl+Enter asks."}
          </p>
          <Button variant="secondary" onClick={() => void ask()} disabled={!instruction || busy || step.at === "quoting"}>
            {step.at === "quoting" ? "Asking" : "Ask"}
            {step.at !== "quoting" && <ArrowRight aria-hidden />}
          </Button>
        </div>
      )}

      {error && (
        <Banner tone="error" compact className="rounded-lg">
          {error}
        </Banner>
      )}
    </div>
  );
}
