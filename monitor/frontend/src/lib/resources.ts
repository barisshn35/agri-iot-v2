import type { Health } from "../components/StatusParts";
import { DASH } from "./fieldfmt";

export type Level = "critical" | "warning" | "neutral";
export interface Server {
  vm: string;
  role: string;
  layer: string;
  health: Health;
  cpu: number | null;
  cores: number | null;
  load1: number | null;
  ram_total: number | null;
  ram_used: number | null;
  ram_pct: number | null;
  disk_total: number | null;
  disk_used: number | null;
  disk_pct: number | null;
  net_rx: number | null;
  net_tx: number | null;
  steal: number | null;
  offset_ms: number | null;
  uptime_s: number | null;
  containers: { count: number; top: { name: string; cpu_cores: number | null; memory_bytes: number | null }[] };
  history: { cpu: [number, number][]; ram_pct: [number, number][] };
  flags: { metric: string; level: "critical" | "warning" }[];
}

export function levelOf(server: Server, metric: string): Level {
  return server.flags.find((f) => f.metric === metric)?.level ?? "neutral";
}

function rank(server: Server): number {
  if (server.health === "down") return 0;
  if (server.flags.some((f) => f.level === "critical")) return 1;
  if (server.flags.some((f) => f.level === "warning")) return 2;
  return 3;
}

export function sortServers(servers: Server[], order: "layer" | "worst"): Server[] {
  if (order === "layer") return servers;
  return servers.map((s, i) => [s, i] as const).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([s]) => s);
}

export function bytes(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return DASH;
  if (value >= 1e12) return `${(value / 1e12).toFixed(1)} TB`;
  if (value >= 1e9) return `${(value / 1e9).toFixed(1)} GB`;
  if (value >= 1e6) return `${Math.round(value / 1e6)} MB`;
  return `${Math.round(value / 1e3)} kB`;
}

export function sparkline(points: [number, number][], width: number, height: number): string {
  if (points.length === 0) return "";
  const xs = points.map((p) => p[0]);
  const x0 = Math.min(...xs);
  const span = Math.max(...xs) - x0 || 1;
  return points
    .map(([t, v]) => `${Math.round(((t - x0) / span) * width)},${Math.round(height - (Math.min(100, Math.max(0, v)) / 100) * height)}`)
    .join(" ");
}
