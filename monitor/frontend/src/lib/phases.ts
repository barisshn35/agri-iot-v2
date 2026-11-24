export const RUN_PHASES = ["warmup", "measure", "outage", "recovery", "drain"] as const;
export type RunPhase = (typeof RUN_PHASES)[number];
export type Stage = "idle" | "prepare" | "run" | "collect" | "unknown";
export type BlockState = "done" | "current" | "next" | "skipped";

const PREPARE = new Set(["versions", "profile", "reset", "services", "capture", "fleet", "firmware"]);
const COLLECT = new Set(["capture_stop", "teardown", "collect"]);
const ALIAS: Record<string, RunPhase> = { window: "measure", fleet_stop: "drain" };
const OUTAGE_ONLY = new Set<RunPhase>(["outage", "recovery"]);

export interface CalendarInput {
  phase: string;
  outageS: number | null;
  startedAt: number | null;
  endsAt: number | null;
  now: number;
}

export interface Calendar {
  stage: Stage;
  blocks: { phase: RunPhase; state: BlockState }[];
  progress: number | null;
  remaining: number | null;
}

export function calendar({ phase, outageS, startedAt, endsAt, now }: CalendarInput): Calendar {
  const current = ALIAS[phase] ?? (RUN_PHASES as readonly string[]).find((p) => p === phase) ?? null;
  let stage: Stage;
  if (phase === "idle") stage = "idle";
  else if (current) stage = "run";
  else if (PREPARE.has(phase)) stage = "prepare";
  else if (COLLECT.has(phase)) stage = "collect";
  else stage = "unknown";
  const index = current ? RUN_PHASES.indexOf(current) : -1;
  const blocks = RUN_PHASES.map((p, i) => {
    let state: BlockState;
    if (outageS === 0 && OUTAGE_ONLY.has(p)) state = "skipped";
    else if (stage === "collect") state = "done";
    else if (stage !== "run") state = "next";
    else state = i < index ? "done" : i === index ? "current" : "next";
    return { phase: p, state };
  });
  let progress: number | null = null;
  let remaining: number | null = null;
  if (stage === "run" && startedAt !== null && endsAt !== null && endsAt > startedAt) {
    progress = Math.min(1, Math.max(0, (now - startedAt) / (endsAt - startedAt)));
    remaining = Math.max(0, endsAt - now);
  }
  return { stage, blocks, progress, remaining };
}
