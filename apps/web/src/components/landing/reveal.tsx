"use client";

import { type ReactNode, useEffect, useRef } from "react";

/**
 * Fades a block up as it scrolls into view (D-196), with the browser's IntersectionObserver.
 * The content is in the page and visible without JavaScript: only a block that starts below the
 * fold is hidden, and only once the observer is ready, so nothing ever flashes or jumps. With
 * reduced motion nothing is hidden at all. Keyboard focus inside a hidden block shows it (CSS).
 */
export function Reveal({ children, className, delay = 0 }: { children: ReactNode; className?: string; delay?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || !("IntersectionObserver" in window)) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    if (el.getBoundingClientRect().top < window.innerHeight * 0.9) return;
    el.dataset.reveal = "hidden";
    const show = () => {
      el.dataset.reveal = "shown";
      io.disconnect();
      el.removeEventListener("focusin", show);
    };
    const io = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && show(), {
      rootMargin: "0px 0px -12% 0px",
    });
    io.observe(el);
    // Keyboard focus never lands on something hidden: focusing inside shows the block at once.
    el.addEventListener("focusin", show);
    return () => {
      io.disconnect();
      el.removeEventListener("focusin", show);
    };
  }, []);
  return (
    <div ref={ref} className={className} style={delay ? { transitionDelay: `${delay}ms` } : undefined}>
      {children}
    </div>
  );
}
