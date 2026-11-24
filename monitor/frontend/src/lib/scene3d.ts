import type { Health, Mode, ServiceRow, VmRow } from "../components/StatusParts";
import { layoutTransit, type LineKind, type TopologyInput } from "./transit";

export type Vec3 = [number, number, number];

export interface SceneInput {
  topology: TopologyInput & { layers: string[] };
  vms: VmRow[];
  mode: Mode;
  placement: string | null;
  wanState: string | null;
  rates: { "field-net": number | null; "wan-a": number | null; "wan-b": number | null };
}

export interface SceneNode {
  name: string;
  role: string;
  kind: string;
  layer: string;
  position: Vec3;
  health: Health | "field";
  services: ServiceRow[];
  down: string[];
  active: boolean;
}

export interface SceneLink {
  id: string;
  kind: LineKind;
  from: Vec3;
  to: Vec3;
  inService: boolean;
  broken: boolean;
  particles: number;
}

export interface ScenePlane {
  layer: string;
  y: number;
  min: [number, number];
  max: [number, number];
}

export interface Scene {
  nodes: SceneNode[];
  links: SceneLink[];
  planes: ScenePlane[];
  center: Vec3;
}

export const LAYER_Y: Record<string, number> = { mgmt: 0, field: 1.8, edge: 3.6, fog: 5.4, wan: 7.2, cloud: 9 };
export const LAYER_X: Record<string, number> = { mgmt: 0, field: -11, edge: -6, fog: -1.6, wan: 2.6, cloud: 6.8 };
export const CAMERAS: Record<"front" | "top" | "iso", { position: Vec3; target: Vec3 }> = {
  front: { position: [0, 5, 20], target: [0, 4.2, 0] },
  top: { position: [0, 26, 0.01], target: [0, 4.2, 0] },
  iso: { position: [10, 13.5, 18], target: [-2, 3.8, 0] },
};
const ACTIVE_ROLE: Record<string, string> = { edge: "edge", fog: "fog", cloud: "cloud" };
const SPACING = 2.8;

function round(v: number): number {
  return Math.round(v * 1000) / 1000;
}

export function particleRate(rate: number | null, kind: LineKind): number {
  if (rate === null || !Number.isFinite(rate) || rate <= 0) return 0;
  const scaled = kind === "field-net" ? 1 + Math.log10(1 + rate) * 1.6 : Math.log10(1 + rate / 1000) * 2.4;
  return Math.min(8, Math.max(0.5, round(scaled)));
}

export function buildScene({ topology, vms, mode, placement, wanState, rates }: SceneInput): Scene {
  const flat = layoutTransit({ topology, vms, mode, placement, wanState });
  const layerOf = new Map(topology.nodes.map((n) => [n.name, n.layer]));
  const floor = new Map<string, Vec3>();
  for (const layer of new Set(flat.stations.map((s) => layerOf.get(s.name) ?? "mgmt"))) {
    const members = flat.stations.filter((s) => (layerOf.get(s.name) ?? "mgmt") === layer);
    const main = members.filter((s) => s.kind !== "esp32").sort((a, b) => a.x - b.x || a.y - b.y);
    const devices = members.filter((s) => s.kind === "esp32").sort((a, b) => a.x - b.x);
    const shift = LAYER_X[layer] ?? 0;
    main.forEach((s, i) => floor.set(s.name, [round(shift + (i - (main.length - 1) / 2) * SPACING), LAYER_Y[layer] ?? 0, 0]));
    devices.forEach((s, i) => floor.set(s.name, [round(shift + (i - (devices.length - 1) / 2) * SPACING * 0.7), LAYER_Y[layer] ?? 0, -2]));
  }
  const nodes: SceneNode[] = flat.stations.map((s) => {
    const layer = layerOf.get(s.name) ?? "mgmt";
    const position: Vec3 = floor.get(s.name) ?? [0, LAYER_Y[layer] ?? 0, 0];
    return {
      name: s.name,
      role: s.role,
      kind: s.kind,
      layer,
      position,
      health: s.health,
      services: s.services,
      down: s.down,
      active: mode === "run" && !!placement && s.kind === "vm" && s.role === ACTIVE_ROLE[placement],
    };
  });
  const at = new Map(nodes.map((n) => [n.name, n.position]));
  const links: SceneLink[] = flat.segments.map((seg) => {
    const source = topology.links.find((l) => l.id === seg.id)!;
    const rate = seg.kind === "field-net" || seg.kind === "wan-a" || seg.kind === "wan-b" ? rates[seg.kind] : null;
    return {
      id: seg.id,
      kind: seg.kind,
      from: at.get(source.a)!,
      to: at.get(source.b)!,
      inService: seg.inService,
      broken: seg.broken,
      particles: seg.inService && !seg.broken ? particleRate(rate, seg.kind) : 0,
    };
  });
  const planes: ScenePlane[] = topology.layers
    .filter((layer) => nodes.some((n) => n.layer === layer))
    .map((layer) => {
      const inside = nodes.filter((n) => n.layer === layer);
      const xs = inside.map((n) => n.position[0]);
      const zs = inside.map((n) => n.position[2]);
      return {
        layer,
        y: LAYER_Y[layer] ?? 0,
        min: [Math.min(...xs) - 1.2, Math.min(...zs) - 1.2],
        max: [Math.max(...xs) + 1.2, Math.max(...zs) + 1.2],
      };
    });
  return { nodes, links, planes, center: [0, 4.2, 0] };
}
