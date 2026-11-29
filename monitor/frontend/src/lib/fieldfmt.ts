import { DASH } from "./format";

export { DASH };
const MAX_FAULTS = 12;
const MAX_FAULT_NAME = 40;

export type Tone = "good" | "warning" | "critical" | "neutral";

export function show(value: number | null | undefined, format: (v: number) => string): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH;
  return format(value);
}

export function faultList(raw: string | null | undefined): string[] {
  if (!raw) return [];
  return raw
    .split(";")
    .map((name) => name.trim().slice(0, MAX_FAULT_NAME))
    .filter(Boolean)
    .slice(0, MAX_FAULTS);
}

export function lastMessage(
  now: number,
  nodewatch: { up: boolean | null; last_seen: number | null } | null | undefined,
  ingestSeen: number | null,
): { age: number | null; source: "nodewatch" | "ingest" | null } {
  if (nodewatch && nodewatch.last_seen !== null) return { age: Math.max(0, now - nodewatch.last_seen), source: "nodewatch" };
  if (ingestSeen !== null) return { age: Math.max(0, now - ingestSeen), source: "ingest" };
  return { age: null, source: null };
}

export function ageTone(age: number | null, staleAfter: number): Tone {
  if (age === null) return "neutral";
  if (age <= staleAfter) return "good";
  if (age <= staleAfter * 5) return "warning";
  return "critical";
}

export function rssiTone(dbm: number | null | undefined): Tone {
  if (dbm === null || dbm === undefined || !Number.isFinite(dbm)) return "neutral";
  if (dbm >= -67) return "good";
  if (dbm >= -80) return "warning";
  return "critical";
}
