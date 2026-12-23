"use client";

import { ArrowRight } from "@phosphor-icons/react";
import { Fragment, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { cn } from "cn";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/field";
import type { Schemas } from "@/lib/api/client";
import { REVISION_PLAN, reviseError, tidyCrewNote } from "@/lib/revise";
import { chatError, DECISION_LABELS, describeOp } from "@/lib/studio";

type Message = Schemas["SongOut"]["messages"][number];
type ChatOut = Schemas["ChatOut"];
type Proposal = NonNullable<ChatOut["regeneration"]>;

/** A message sent from this dock, with the crew's structured answer (kept for this visit). */
export type Exchange = { text: string; result: ChatOut };

export type ChatDockProps = {
  messages: Message[];
  exchanges: Exchange[];
  onSend: (text: string) => Promise<ChatOut>;
  /** Run a proposed new-audio change: the existing regeneration with the quoted entry stage. */
  onConfirm: (instruction: string, proposal: Proposal) => Promise<unknown>;
  /** Why a new-audio change can't run right now (the GPU is stopped, a version is being made). */
  confirmBlockedBecause: string | null;
  nextVersion: number;
};

/**
 * The Studio's chat: ask for a change in words. Each answer says what was decided (mix change,
 * new audio, both, or a question), lists the changes applied, adjusted or refused, and for new
 * audio shows a confirm card; nothing runs on the GPU until it is confirmed (D-077).
 */
export function ChatDock({ messages, exchanges, onSend, onConfirm, confirmBlockedBecause, nextVersion }: ChatDockProps) {
  const id = useId();
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const log = useRef<HTMLOListElement>(null);

  const byReply = new Map(exchanges.map((x) => [x.result.reply_message_id, x]));
  const known = new Set(messages.map((m) => m.id));
  const sorted = [...messages].sort((a, b) => a.seq - b.seq);
  // Answers that the song's message list doesn't show yet (it refreshes after each send).
  const fresh = exchanges.filter((x) => !known.has(x.result.reply_message_id));

  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [messages.length, exchanges.length]);

  async function send() {
    const text = draft.trim();
    if (!text || sending) return;
    setSending(true);
    setError(null);
    try {
      await onSend(text);
      setDraft("");
    } catch (err) {
      setError(chatError(err));
    } finally {
      setSending(false);
    }
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      void send();
    }
  }

  return (
    <section aria-labelledby={`${id}-heading`} className="flex min-h-0 flex-1 flex-col">
      <h2 id={`${id}-heading`} className="px-5 pt-5 pb-1 text-heading font-semibold text-n1">
        Session
      </h2>
      <ol
        ref={log}
        aria-label="Conversation"
        aria-live="polite"
        aria-relevant="additions"
        className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-5 pt-3 pb-5"
      >
        {sorted.map((m) => (
          <Line key={m.id} mine={m.role === "user"} text={m.role === "user" ? m.content : tidyCrewNote(m.content)}>
            {byReply.has(m.id) && (
              <Answer x={byReply.get(m.id)!} onConfirm={onConfirm} blockedBecause={confirmBlockedBecause} nextVersion={nextVersion} />
            )}
          </Line>
        ))}
        {fresh.map((x) => (
          <Fragment key={x.result.reply_message_id}>
            <Line mine text={x.text} />
            <Line mine={false} text={x.result.reply}>
              <Answer x={x} onConfirm={onConfirm} blockedBecause={confirmBlockedBecause} nextVersion={nextVersion} />
            </Line>
          </Fragment>
        ))}
        {sorted.length === 0 && fresh.length === 0 && (
          <li className="text-ui text-n2">Ask for a change in your own words, like “more reverb on the chorus” or “turn it down 2 dB”.</li>
        )}
      </ol>

      <div className="liquid-glass mx-3 mb-3 flex flex-col gap-3 rounded-3xl bg-white/[0.03] px-4 pt-3.5 pb-4">
        <label htmlFor={id} className="text-ui font-semibold text-n1">
          Ask for a change
        </label>
        <Textarea
          id={id}
          value={draft}
          onChange={(e) => setDraft(e.currentTarget.value)}
          onKeyDown={onKeyDown}
          rows={3}
          maxLength={2000}
          disabled={sending}
          aria-describedby={`${id}-help`}
          placeholder="e.g. more reverb from 1:20 to 1:30"
          className="resize-none rounded-2xl border-n4 bg-black/40 px-3.5 py-2.5 text-ui placeholder:text-n3 placeholder:italic"
        />
        <div className="flex items-center justify-between gap-3">
          <p id={`${id}-help`} className="text-caption text-n2">
            Mix changes apply at once. New audio waits for your OK. Ctrl+Enter asks.
          </p>
          <Button variant="secondary" onClick={() => void send()} disabled={!draft.trim() || sending}>
            {sending ? "Asking" : "Ask"}
            {!sending && <ArrowRight aria-hidden />}
          </Button>
        </div>
        {error && (
          <Banner tone="error" compact className="rounded-lg">
          {error}
        </Banner>
        )}
      </div>
    </section>
  );
}

function Line({ mine, text, children }: { mine: boolean; text: string; children?: ReactNode }) {
  return (
    <li className="flex flex-col gap-1">
      <span className={cn("label", mine && "text-n1")}>
        {mine ? "You" : "Crew"}
      </span>
      <p className={cn("text-ui whitespace-pre-line", mine ? "text-n1" : "text-n2")}>{text}</p>
      {children}
    </li>
  );
}

function Answer({
  x,
  onConfirm,
  blockedBecause,
  nextVersion,
}: {
  x: Exchange;
  onConfirm: ChatDockProps["onConfirm"];
  blockedBecause: string | null;
  nextVersion: number;
}) {
  const r = x.result;
  return (
    <div className="mt-1 flex flex-col gap-2">
      <span className="self-start rounded-full border border-n5 px-2.5 py-0.5 text-caption text-n1">{DECISION_LABELS[r.kind] ?? r.kind}</span>
      {r.applied.length > 0 && (
        <ul aria-label="Changes applied" className="flex flex-col gap-0.5 text-ui text-n1">
          {r.applied.map((op, i) => (
            <li key={i}>{describeOp(op)}</li>
          ))}
        </ul>
      )}
      {r.clamped.length > 0 && (
        <ul aria-label="Adjusted to the allowed range" className="flex flex-col gap-0.5 text-caption text-n2">
          {r.clamped.map((c, i) => (
            <li key={i}>Adjusted: {c}</li>
          ))}
        </ul>
      )}
      {r.rejected.length > 0 && (
        <ul aria-label="Not applied" className="flex flex-col gap-0.5 text-caption text-n2">
          {r.rejected.map((c, i) => (
            <li key={i}>Not applied: {c}</li>
          ))}
        </ul>
      )}
      {r.regeneration && (
        <ConfirmCard instruction={x.text} proposal={r.regeneration} onConfirm={onConfirm} blockedBecause={blockedBecause} nextVersion={nextVersion} />
      )}
    </div>
  );
}

type CardState = "open" | "sending" | "sent" | "dismissed";

function ConfirmCard({
  instruction,
  proposal,
  onConfirm,
  blockedBecause,
  nextVersion,
}: {
  instruction: string;
  proposal: Proposal;
  onConfirm: ChatDockProps["onConfirm"];
  blockedBecause: string | null;
  nextVersion: number;
}) {
  const [state, setState] = useState<CardState>("open");
  const [error, setError] = useState<string | null>(null);
  if (state === "dismissed") return <p className="text-caption text-n3">Not now. You can ask again any time.</p>;
  if (state === "sent") return <p role="status" className="text-ui text-n1">Started. Version {nextVersion} is on its way.</p>;
  const blocked = proposal.needs_gpu ? blockedBecause : null;

  async function confirm() {
    setState("sending");
    setError(null);
    try {
      await onConfirm(instruction, proposal);
      setState("sent");
    } catch (err) {
      setState("open");
      setError(reviseError(err));
    }
  }

  return (
    <div className="flex flex-col gap-2.5 rounded-2xl border border-n5 bg-black/40 px-3.5 py-3">
      <p className="text-ui text-n1">{REVISION_PLAN[proposal.entry_stage] ?? "The crew picks it up from there."}</p>
      <p className="text-caption text-n2">
        {proposal.needs_gpu ? "This makes new audio on the rented GPU." : "This runs on the CPU, no GPU."} The song keeps its history.
      </p>
      <p className="text-caption text-n2">{editsStay(proposal.edits_left_behind, nextVersion)}</p>
      {blocked && <p className="text-caption text-n2">{blocked}</p>}
      <div className="flex items-center gap-2">
        <Button size="sm" onClick={() => void confirm()} disabled={!!blocked || state === "sending"}>
          {state === "sending" ? "Starting" : `Make version ${nextVersion}`}
        </Button>
        <Button size="sm" variant="ghost" onClick={() => setState("dismissed")} disabled={state === "sending"}>
          Not now
        </Button>
      </div>
      {error && (
        <Banner tone="error" compact className="rounded-lg">
          {error}
        </Banner>
      )}
    </div>
  );
}

/** Edits never carry over to a new version (D-083): say so on the card that makes one. */
export function editsStay(left: number, nextVersion: number): string {
  const current = nextVersion - 1;
  if (left === 0) return `Version ${nextVersion} starts with no mix edits.`;
  return `Your ${left} mix edit${left === 1 ? "" : "s"} stay${left === 1 ? "s" : ""} on version ${current}; version ${nextVersion} starts without ${left === 1 ? "it" : "them"}.`;
}
