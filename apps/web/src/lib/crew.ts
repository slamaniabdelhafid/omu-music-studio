import type { Schemas } from "@/lib/api/client";

type Stage = Schemas["Stage"];
type StageStatus = Schemas["StageStatus"];

/**
 * The crew: each role owns one or more pipeline stages and stamps the song's card when its
 * work is done. Names are the musician's words, not the pipeline's.
 */
export const CREW = [
  { role: "Director", stages: ["direction", "reference_analysis", "sample_analysis"], does: "Reads your idea and sets the direction" },
  { role: "Arranger", stages: ["blueprint"], does: "Plans the sections, tempo and key" },
  { role: "Session crew", stages: ["generation"], does: "Records several takes" },
  { role: "Critic", stages: ["critic", "selection"], does: "Listens to every take and picks the best" },
  { role: "Mixer", stages: ["mixing"], does: "Balances the parts" },
  { role: "Mastering", stages: ["mastering"], does: "Finishes the sound for release" },
] as const satisfies readonly { role: string; stages: readonly Stage[]; does: string }[];

export type CrewRole = (typeof CREW)[number]["role"];

export type StampState = "waiting" | "working" | "stamped" | "kept" | "stopped";

export function roleStates(
  stages: { stage: Stage; status: StageStatus }[],
  currentStage: Stage | null | undefined,
  runStatus: Schemas["JobStatus"],
): Record<CrewRole, StampState> {
  const byStage = new Map(stages.map((s) => [s.stage, s.status]));
  const out = {} as Record<CrewRole, StampState>;
  for (const member of CREW) {
    const statuses = member.stages.map((st) => byStage.get(st));
    const mine = (member.stages as readonly Stage[]).includes(currentStage as Stage);
    if (statuses.some((s) => s === "failed")) out[member.role] = "stopped";
    else if (mine && (runStatus === "running" || runStatus === "queued")) out[member.role] = "working";
    else if (statuses.some((s) => s === "succeeded")) out[member.role] = "stamped";
    else if (statuses.every((s) => s === "inherited" || s === "skipped") && statuses.some((s) => s === "inherited"))
      out[member.role] = "kept";
    else out[member.role] = "waiting";
  }
  return out;
}

const STAGE_TO_ROLE = new Map<Stage, CrewRole>(
  CREW.flatMap((m) => m.stages.map((s) => [s as Stage, m.role] as const)),
);

export function roleForStage(stage: Stage): CrewRole | undefined {
  return STAGE_TO_ROLE.get(stage);
}

const ORDER: Stage[] = [
  "direction", "reference_analysis", "sample_analysis", "blueprint", "generation",
  "critic", "selection", "mixing", "mastering",
];
// Mirrors the API's pricing: a run that re-enters at the critic or later reuses existing takes.
const CHEAP: ReadonlySet<Stage> = new Set<Stage>(["critic", "selection", "mixing", "mastering"]);

/** Where a retry of a failed run would resume, its price, and who picks the work back up. */
export function retryPlan(
  stages: { stage: Stage; status: StageStatus }[],
  entryStage: Stage,
  costs: { full_generation: number; cheap_regeneration: number },
): { entry: Stage; credits: number; role: CrewRole | undefined } {
  const status = new Map(stages.map((s) => [s.stage, s.status]));
  const done = new Set<StageStatus>(["succeeded", "skipped", "inherited"]);
  const entry = ORDER.slice(ORDER.indexOf(entryStage)).find((s) => !done.has(status.get(s) as StageStatus)) ?? entryStage;
  return {
    entry,
    credits: CHEAP.has(entry) ? costs.cheap_regeneration : costs.full_generation,
    role: roleForStage(entry),
  };
}

/** A finished version's crew card: roles whose work starts at or after where the run entered
 *  did new work ("stamped"); roles entirely before it reused the earlier version's ("kept"). */
export function versionStates(entry: Stage | null | undefined): Record<CrewRole, StampState> {
  const from = ORDER.indexOf(entry ?? "direction");
  const out = {} as Record<CrewRole, StampState>;
  for (const member of CREW) {
    const last = Math.max(...member.stages.map((s) => ORDER.indexOf(s as Stage)));
    out[member.role] = last >= from ? "stamped" : "kept";
  }
  return out;
}
