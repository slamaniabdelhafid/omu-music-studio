import type { Schemas } from "@/lib/api/client";
import { trackLabel } from "@/lib/studio";

type Settings = Schemas["TrackSettings"];

function pan(value: number): string {
  if (Math.abs(value) < 0.005) return "C";
  return `${Math.round(Math.abs(value) * 100)}${value < 0 ? "L" : "R"}`;
}

const db = (value: number) => `${value > 0 ? "+" : ""}${value.toFixed(1)} dB`;

/**
 * The lane headers: each track's name and where its edits leave it (level, pan, mute, solo,
 * how many processors). Read-only in this step; hand edits come with the mixer (studio-ui-plan §7).
 */
export function TrackList({ tracks, effective }: { tracks: string[]; effective: Record<string, Settings> | undefined }) {
  return (
    <ul aria-label="Tracks" className="flex flex-col">
      {tracks.map((t) => {
        const s = effective?.[t];
        const processors = s?.chain?.length ?? 0;
        return (
          <li key={t} className="flex h-[113px] flex-col justify-center gap-2 border-b border-n6 px-4">
            <span className="text-ui font-semibold text-n1">{trackLabel(t)}</span>
            <dl className="tabular grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-caption">
              <dt className="text-n3">Level</dt>
              <dd className="text-n2">{db(s?.gain_db ?? 0)}</dd>
              <dt className="text-n3">Pan</dt>
              <dd className="text-n2">{pan(s?.pan ?? 0)}</dd>
              <dt className="text-n3">Effects</dt>
              <dd className="text-n2">{processors === 0 ? "None" : processors}</dd>
            </dl>
            {(s?.muted || s?.soloed) && (
              <p className="label flex gap-1.5">
                {s.muted && <span className="rounded-full border border-n4 px-2 text-n1">Muted</span>}
                {s.soloed && <span className="rounded-full border border-n4 px-2 text-n1">Solo</span>}
              </p>
            )}
          </li>
        );
      })}
    </ul>
  );
}
