"use client";

import { ArrowRight, Check } from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { LANDING_COPY } from "./copy";

const TYPE_MS = 60;
const RESET_MS = 4000;

/** Types `text` one character every 60 ms while `active`; instant with reduced motion. */
function useTypewriter(text: string, active: boolean, instant: boolean): string {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!active || instant) return;
    let i = 0;
    const timer = setInterval(() => {
      i += 1;
      setCount(i);
      if (i >= text.length) clearInterval(timer);
    }, TYPE_MS);
    return () => {
      clearInterval(timer);
      setCount(0); // start from nothing the next time it opens
    };
  }, [text, active, instant]);
  if (!active) return "";
  return instant ? text : text.slice(0, count);
}

/**
 * The email-capture CTA, built in full to the owner's spec: a button that opens an email field
 * whose placeholder types itself in, an arrow that becomes a check on submit while the
 * confirmation types in, and a reset to the button after 4 seconds.
 *
 * NO BACKEND (D-046): submitting stores nothing and sends nothing. It only renders when
 * NEXT_PUBLIC_LANDING_WAITLIST=true; a real waitlist belongs to the SaaS phase.
 */
export function WaitlistCta() {
  const reduce = useReducedMotion() ?? false;
  const [state, setState] = useState<"button" | "form" | "sent">("button");
  const [email, setEmail] = useState("");
  const inputId = useId();
  const resetTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const placeholder = useTypewriter(LANDING_COPY.emailPlaceholder, state === "form", reduce);
  const confirmation = useTypewriter(LANDING_COPY.emailConfirmation, state === "sent", reduce);

  useEffect(() => () => {
    if (resetTimer.current) clearTimeout(resetTimer.current);
  }, []);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (state !== "form") return;
    setEmail("");
    setState("sent");
    resetTimer.current = setTimeout(() => setState("button"), RESET_MS);
  }

  const pop = reduce
    ? { initial: false as const, animate: { opacity: 1 }, exit: { opacity: 0 } }
    : { initial: { opacity: 0, scale: 0.95 }, animate: { opacity: 1, scale: 1 }, exit: { opacity: 0, scale: 0.95 } };

  return (
    <AnimatePresence mode="wait">
      {state === "button" ? (
        <motion.button
          key="button"
          type="button"
          {...pop}
          transition={{ duration: 0.2 }}
          onClick={() => setState("form")}
          className="cursor-pointer rounded-full border border-white/10 px-10 py-3 text-[14px] font-medium text-white/90 backdrop-blur-sm transition-all duration-300 hover:border-white/30 hover:bg-white/[0.02]"
        >
          {LANDING_COPY.waitlistButton}
        </motion.button>
      ) : (
        <motion.form
          key="form"
          {...pop}
          transition={{ duration: 0.2 }}
          onSubmit={submit}
          className="flex w-full max-w-[320px] items-center gap-2 rounded-full border border-white/20 bg-white/[0.02] py-1.5 pr-1.5 pl-5 text-[14px] font-medium backdrop-blur-sm transition-colors duration-300 focus-within:border-white/40"
        >
          <label htmlFor={inputId} className="sr-only">
            {LANDING_COPY.emailLabel}
          </label>
          <input
            id={inputId}
            type="email"
            required
            autoFocus
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.currentTarget.value)}
            disabled={state === "sent"}
            placeholder={state === "sent" ? confirmation : placeholder}
            className="min-w-0 flex-1 bg-transparent text-white placeholder-white/45 outline-none"
          />
          <button
            type="submit"
            disabled={state === "sent"}
            aria-label={state === "sent" ? LANDING_COPY.emailConfirmation : "Request an invite"}
            className="grid size-8 shrink-0 cursor-pointer place-items-center rounded-full bg-white text-black"
          >
            {state === "sent" ? <Check aria-hidden className="size-4" /> : <ArrowRight aria-hidden className="size-4" />}
          </button>
          <span role="status" className="sr-only">
            {state === "sent" ? LANDING_COPY.emailConfirmation : ""}
          </span>
        </motion.form>
      )}
    </AnimatePresence>
  );
}
