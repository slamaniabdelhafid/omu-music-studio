"use client";

import { useEffect, useRef } from "react";
import { columns, type Peaks } from "@/lib/daw/peaks";

/**
 * Draws the real waveform of a slice of a source file: [from, to) seconds, `width` CSS pixels wide.
 * Only the visible part of a clip is ever drawn, so a long clip at a high zoom never needs a
 * canvas wider than the screen.
 */
export function WaveformCanvas({ peaks, from, to, width, height, color }: { peaks: Peaks | undefined; from: number; to: number; width: number; height: number; color: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.floor(width * dpr));
    const h = Math.max(1, Math.floor(height * dpr));
    if (c.width !== w) c.width = w;
    if (c.height !== h) c.height = h;
    const g = c.getContext("2d");
    if (!g) return;
    g.clearRect(0, 0, w, h);
    if (!peaks) return;
    const cols = columns(peaks, from, to, w);
    const mid = h / 2;
    g.fillStyle = color;
    for (let x = 0; x < cols.length; x++) {
      const a = Math.max(1, Math.min(1, cols[x]) * mid * 0.95);
      g.fillRect(x, mid - a, 1, a * 2);
    }
  }, [peaks, from, to, width, height, color]);
  return <canvas ref={ref} aria-hidden style={{ width, height }} className="pointer-events-none block" />;
}
