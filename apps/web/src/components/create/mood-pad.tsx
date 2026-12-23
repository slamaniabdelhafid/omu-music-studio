"use client";

import { animate, motion, useMotionTemplate, useMotionValue, useReducedMotion, useTransform } from "motion/react";
import { useCallback, useEffect, useId, useRef, type PointerEvent } from "react";
import { cn } from "cn";
import { axisText, cornerOf, CORNERS, feeling } from "@/lib/mood";

export type Mood = { valence: number; energy: number };

const clamp = (v: number) => Math.max(-1, Math.min(1, v));
const round = (v: number) => Math.round(v * 100) / 100;

const CORNER_POSITION = {
  Tense: "top-3 left-3",
  Euphoric: "top-3 right-3 text-right",
  Melancholy: "bottom-3 left-3",
  Serene: "bottom-3 right-3 text-right",
} as const;

/**
 * The mood pad, the screen's signature control. Drag the dot: left is darker, right brighter,
 * up more intense, down calmer. The field tints toward the dot and the corner it's in lights up.
 * Keyboard and screen-reader users get two real sliders (mood, energy) that drive the same dot;
 * keyboard moves are instant (keyboard actions never animate), pointer drags follow a light spring.
 */
export function MoodPad({ value, onChange }: { value: Mood; onChange: (next: Mood) => void }) {
  const pad = useRef<HTMLDivElement>(null);
  const moodInput = useRef<HTMLInputElement>(null);
  const dragging = useRef(false);
  // The last value this pad emitted, so changes from the sliders or a reset (external to the
  // drag) move the dot instantly without cutting a drag's spring short.
  const emitted = useRef(value);
  const reduce = useReducedMotion();
  const ids = { label: useId(), hint: useId() };

  const x = useMotionValue((value.valence + 1) / 2);
  const y = useMotionValue((1 - value.energy) / 2);
  const left = useTransform(x, (v) => `${v * 100}%`);
  const top = useTransform(y, (v) => `${v * 100}%`);
  // The field glows toward the dot: one soft white light over black, no new colours (D-046).
  const field = useMotionTemplate`radial-gradient(circle at ${left} ${top}, rgb(255 255 255 / 0.14) 0%, rgb(255 255 255 / 0.05) 28%, rgb(255 255 255 / 0.015) 62%)`;

  const place = useCallback(
    (valence: number, energy: number, how: "spring" | "instant") => {
      const tx = (valence + 1) / 2;
      const ty = (1 - energy) / 2;
      if (how === "instant" || reduce) {
        x.jump(tx);
        y.jump(ty);
      } else {
        const spring = { type: "spring" as const, duration: 0.35, bounce: 0.15 };
        animate(x, tx, spring);
        animate(y, ty, spring);
      }
    },
    [reduce, x, y],
  );

  useEffect(() => {
    const own = emitted.current.valence === value.valence && emitted.current.energy === value.energy;
    if (!own && !dragging.current) place(value.valence, value.energy, "instant");
  }, [value.valence, value.energy, place]);

  function emit(next: Mood) {
    emitted.current = next;
    onChange(next);
  }

  function fromSlider(next: Mood) {
    emitted.current = next;
    place(next.valence, next.energy, "instant");
    onChange(next);
  }

  function fromPointer(e: PointerEvent<HTMLDivElement>) {
    const rect = pad.current!.getBoundingClientRect();
    const valence = round(clamp(((e.clientX - rect.left) / rect.width) * 2 - 1));
    const energy = round(clamp(1 - ((e.clientY - rect.top) / rect.height) * 2));
    place(valence, energy, "spring");
    emit({ valence, energy });
  }

  const corner = cornerOf(value.valence, value.energy);
  const word = feeling(value.valence, value.energy);

  return (
    <div className="group flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-4">
        <span id={ids.label} className="text-ui font-semibold text-n1">
          Mood
        </span>
        <span className="font-serif text-title leading-none text-n1 first-letter:uppercase">
          {word}
        </span>
      </div>

      <div role="group" aria-labelledby={ids.label} className="grid grid-cols-[auto_1fr_auto] grid-rows-[auto_1fr_auto] items-center gap-x-2 gap-y-1.5">
        <span aria-hidden className="col-start-2 text-center text-caption text-n3">
          more intense
        </span>
        <span aria-hidden className="col-start-1 row-start-2 text-caption text-n3">
          darker
        </span>

        <motion.div
          ref={pad}
          aria-hidden
          onPointerDown={(e) => {
            dragging.current = true;
            e.currentTarget.setPointerCapture(e.pointerId);
            // Arrow keys keep working after a click: focus the mood slider (no scroll jump).
            moodInput.current?.focus({ preventScroll: true });
            fromPointer(e);
          }}
          onPointerMove={(e) => dragging.current && fromPointer(e)}
          onPointerUp={() => (dragging.current = false)}
          onPointerCancel={() => (dragging.current = false)}
          onLostPointerCapture={() => (dragging.current = false)}
          style={{ backgroundImage: field }}
          className="relative col-start-2 row-start-2 aspect-square w-full cursor-crosshair touch-none rounded-3xl border border-n4 select-none group-has-[input:focus-visible]:outline-2 group-has-[input:focus-visible]:outline-offset-4 group-has-[input:focus-visible]:outline-n1"
        >
          <span className="absolute inset-x-0 top-1/2 h-px bg-n6" />
          <span className="absolute inset-y-0 left-1/2 w-px bg-n6" />
          {CORNERS.map((c) => (
            <span
              key={c.name}
              className={cn(
                // Corner feelings as glass pills; the one the dot is in lights up (D-046).
                "glass-pill label absolute px-2.5 py-1 transition-[color,box-shadow] duration-150",
                CORNER_POSITION[c.name],
                corner === c.name ? "text-n1 ring-1 ring-white/35 ring-inset" : "text-n3",
              )}
            >
              {c.name}
            </span>
          ))}
          <motion.div
            style={{ left, top }}
            className="absolute size-7 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-n1 bg-n9 shadow-[0_0_0_4px_rgb(255_255_255/0.15)]"
          />
        </motion.div>

        <span aria-hidden className="col-start-3 row-start-2 text-caption text-n3">
          brighter
        </span>
        <span aria-hidden className="col-start-2 row-start-3 text-center text-caption text-n3">
          calmer
        </span>
      </div>

      {/* The accessible controls: two standard sliders driving the same dot. */}
      <input
        ref={moodInput}
        type="range"
        min={-1}
        max={1}
        step={0.1}
        value={value.valence}
        aria-label="Mood, dark to bright"
        aria-valuetext={axisText(value.valence, "Darker", "Brighter")}
        aria-describedby={ids.hint}
        onChange={(e) => fromSlider({ ...value, valence: round(Number(e.currentTarget.value)) })}
        className="sr-only"
      />
      <input
        type="range"
        min={-1}
        max={1}
        step={0.1}
        value={value.energy}
        aria-label="Energy, calm to intense"
        aria-valuetext={axisText(value.energy, "Calmer", "More intense")}
        aria-describedby={ids.hint}
        onChange={(e) => fromSlider({ ...value, energy: round(Number(e.currentTarget.value)) })}
        className="sr-only"
      />
      <p id={ids.hint} className="hidden text-caption text-n2 group-has-[input:focus-visible]:block">
        Arrow keys move the dot. Tab switches between mood and energy.
      </p>
    </div>
  );
}
