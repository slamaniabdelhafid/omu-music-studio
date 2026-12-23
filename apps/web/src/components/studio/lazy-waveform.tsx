"use client";

import dynamic from "next/dynamic";

/** wavesurfer.js loads only in the browser and only on the Studio, never in other screens' bundles. */
export const LazyWaveform = dynamic(() => import("./waveform").then((m) => m.Waveform), {
  ssr: false,
  loading: () => <div aria-hidden className="h-[130px] animate-pulse bg-n8" />,
});
