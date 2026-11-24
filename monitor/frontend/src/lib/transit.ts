import type { Health, Mode, ServiceRow, VmRow } from "../components/StatusParts";

export type LineKind = "field-net" | "wan-a" | "wan-b" | "mgmt-net" | "wireguard" | "wifi";
export type Point = [number, number];

export interface TopologyInput {
  nodes: { name: string; role: string; kind: string; layer: string }[];
  links: { id: string; kind: string; a: string; b: string }[];
}

export interface MapInput {
  topology: TopologyInput;
  vms: VmRow[];
  mode: Mode;
  placement: string | null;
  wanState: string | null;
}

export interface MapStation {
  name: string;
  role: string;
  kind: string;
  x: number;
  y: number;
  health: Health | "field";
  interchange: boolean;
  down: string[];
  services: ServiceRow[];
  label: "above" | "below" | "left" | "right";
}

export interface MapSegment {
  id: string;
  kind: LineKind;
  points: Point[];
  inService: boolean;
  broken: boolean;
}

export interface TransitMap {
  width: number;
  height: number;
  stations: MapStation[];
  segments: MapSegment[];
  busY: number;
}

const WIDTH = 1000;
const HEIGHT = 560;
const TRUNK_Y = 250;
const BUS_Y = 490;
const FIXED: Record<string, { x: number; y: number; label: MapStation["label"] }> = {
  hub: { x: 120, y: 190, label: "right" },
  fog: { x: 560, y: TRUNK_Y, label: "above" },
  router: { x: 745, y: TRUNK_Y, label: "below" },
  cloud: { x: 900, y: 110, label: "above" },
  access: { x: 120, y: BUS_Y, label: "below" },
  monitoring: { x: 900, y: BUS_Y, label: "below" },
};
const LINE_KINDS = new Set<LineKind>(["field-net", "wan-a", "wan-b", "wireguard", "wifi"]);

function edgeRows(count: number): number[] {
  if (count <= 0) return [];
  const span = Math.min(260, 130 * (count - 1));
  const top = TRUNK_Y - span / 2;
  return Array.from({ length: count }, (_, i) => (count === 1 ? TRUNK_Y - 110 : top + (span * i) / (count - 1)));
}

function place(topology: TopologyInput): Map<string, { x: number; y: number; label: MapStation["label"] }> {
  const at = new Map<string, { x: number; y: number; label: MapStation["label"] }>();
  const byRole = (role: string) => topology.nodes.filter((n) => n.role === role);
  const edges = byRole("edge");
  edgeRows(edges.length).forEach((y, i) => {
    const last = edges.length - 1;
    const label: MapStation["label"] = i === 0 ? "above" : i === last ? "below" : "left";
    at.set(edges[i].name, { x: 360, y, label });
  });
  const devices = topology.nodes.filter((n) => n.kind === "esp32");
  devices.forEach((n, i) => {
    const x = 120 + (i - (devices.length - 1) / 2) * 100;
    at.set(n.name, { x, y: 60, label: "above" });
  });
  for (const n of topology.nodes) {
    const fixed = FIXED[n.role] ?? FIXED[n.kind];
    if (fixed && !at.has(n.name)) at.set(n.name, fixed);
  }
  return at;
}

function route(kind: string, a: Point, b: Point): Point[] {
  if (kind === "mgmt-net") return [a, [a[0], BUS_Y], b];
  const [ax, ay] = a;
  const [bx, by] = b;
  const dx = bx - ax;
  const dy = by - ay;
  if (dx === 0 || dy === 0) return [a, b];
  const diag = Math.min(Math.abs(dx), Math.abs(dy));
  if (kind === "wifi") return [a, [ax, by - Math.sign(dy) * diag], b];
  if (Math.abs(dx) >= Math.abs(dy)) {
    const mid: Point = [ax + Math.sign(dx) * diag, by];
    return [a, mid, b];
  }
  return [a, [ax, ay + Math.sign(dy) * (Math.abs(dy) - diag)], b];
}

function inService(kind: string, mode: Mode, placement: string | null): boolean {
  if (mode !== "run" || !placement) return false;
  if (kind === "field-net") return true;
  if (kind === "wan-a" || kind === "wan-b") return placement === "cloud";
  return false;
}

export function layoutTransit({ topology, vms, mode, placement, wanState }: MapInput): TransitMap {
  const at = place(topology);
  const rows = new Map(vms.map((v) => [v.vm, v]));
  const lineCount = new Map<string, Set<string>>();
  for (const link of topology.links) {
    if (!LINE_KINDS.has(link.kind as LineKind)) continue;
    for (const end of [link.a, link.b]) {
      if (!lineCount.has(end)) lineCount.set(end, new Set());
      lineCount.get(end)!.add(link.kind);
    }
  }
  const stations: MapStation[] = topology.nodes.map((n) => {
    const pos = at.get(n.name) ?? { x: WIDTH / 2, y: HEIGHT / 2, label: "below" as const };
    const row = rows.get(n.name);
    const kinds = lineCount.get(n.name) ?? new Set<string>();
    return {
      name: n.name,
      role: n.role,
      kind: n.kind,
      x: pos.x,
      y: pos.y,
      health: n.kind === "esp32" ? "field" : row?.health ?? "unknown",
      interchange: n.kind === "vm" && kinds.size >= 2 && !kinds.has("wireguard"),
      down: (row?.services ?? []).filter((s) => s.state === "down").map((s) => s.job),
      services: row?.services ?? [],
      label: pos.label,
    };
  });
  const point = (name: string): Point => {
    const s = stations.find((st) => st.name === name)!;
    return [s.x, s.y];
  };
  const segments: MapSegment[] = topology.links
    .filter((l) => at.has(l.a) && at.has(l.b))
    .map((l) => ({
      id: l.id,
      kind: l.kind as LineKind,
      points: route(l.kind, point(l.a), point(l.b)),
      inService: inService(l.kind, mode, placement),
      broken: (l.kind === "wan-a" || l.kind === "wan-b") && wanState === "down",
    }));
  return { width: WIDTH, height: HEIGHT, stations, segments, busY: BUS_Y };
}
