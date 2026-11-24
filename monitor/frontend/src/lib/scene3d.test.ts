import { describe, expect, it } from "vitest";
import topology from "../../../app/topology.json";
import { CAMERAS, buildScene, particleRate, type SceneInput } from "./scene3d";
import type { VmRow } from "../components/StatusParts";

function vms(overrides: Record<string, Partial<VmRow>> = {}): VmRow[] {
  return topology.nodes
    .filter((n) => n.kind !== "esp32")
    .map((n) => ({ vm: n.name, role: n.role, layer: n.layer, health: n.kind === "hub" ? "not_provisioned" : "up", services: [], ...overrides[n.name] })) as VmRow[];
}

function input(partial: Partial<SceneInput> = {}): SceneInput {
  return {
    topology, vms: vms(), mode: "idle", placement: null, wanState: null,
    rates: { "field-net": null, "wan-a": null, "wan-b": null }, ...partial,
  };
}

describe("buildScene", () => {
  it("places every inventory node once, on the height of its layer", () => {
    const scene = buildScene(input());
    expect(scene.nodes.map((n) => n.name).sort()).toEqual(topology.nodes.map((n) => n.name).sort());
    const height = (name: string) => scene.nodes.find((n) => n.name === name)!.position[1];
    expect(height("edge1")).toBe(height("edge2"));
    expect(height("fog")).toBeGreaterThan(height("edge1"));
    expect(height("cloud")).toBeGreaterThan(height("router"));
    expect(height("n1")).toBe(height("hub"));
  });

  it("draws one plane per layer that holds nodes", () => {
    const scene = buildScene(input());
    expect(scene.planes.map((p) => p.layer).sort()).toEqual([...topology.layers].sort());
    for (const plane of scene.planes) {
      const inside = scene.nodes.filter((n) => n.layer === plane.layer);
      expect(inside.every((n) => n.position[1] === plane.y)).toBe(true);
    }
  });

  it("joins links to the positions of their stations", () => {
    const scene = buildScene(input());
    for (const link of scene.links) {
      const source = topology.links.find((l) => l.id === link.id)!;
      expect(link.from).toEqual(scene.nodes.find((n) => n.name === source.a)!.position);
      expect(link.to).toEqual(scene.nodes.find((n) => n.name === source.b)!.position);
    }
  });

  it("has no particles while idle", () => {
    const scene = buildScene(input({ rates: { "field-net": 140, "wan-a": 50000, "wan-b": 50000 } }));
    expect(scene.links.every((l) => l.particles === 0)).toBe(true);
  });

  it("flows on the lines in service, scaled by the counter rates, and stops on a broken WAN", () => {
    const run = buildScene(input({ mode: "run", placement: "cloud", wanState: "up", rates: { "field-net": 140, "wan-a": 50000, "wan-b": 50000 } }));
    const byKind = (kind: string) => run.links.filter((l) => l.kind === kind);
    expect(byKind("field-net").every((l) => l.particles > 0)).toBe(true);
    expect(byKind("wan-a")[0].particles).toBeGreaterThan(0);
    const outage = buildScene(input({ mode: "run", placement: "cloud", wanState: "down", rates: { "field-net": 140, "wan-a": 0, "wan-b": 0 } }));
    expect(outage.links.filter((l) => l.kind === "wan-a" || l.kind === "wan-b").every((l) => l.broken && l.particles === 0)).toBe(true);
  });

  it("marks the active decision node of the placement", () => {
    expect(buildScene(input({ mode: "run", placement: "fog" })).nodes.filter((n) => n.active).map((n) => n.name)).toEqual(["fog"]);
    expect(buildScene(input({ mode: "run", placement: "edge" })).nodes.filter((n) => n.active).map((n) => n.name).sort()).toEqual(["edge1", "edge2"]);
    expect(buildScene(input()).nodes.some((n) => n.active)).toBe(false);
  });
});

describe("particleRate", () => {
  it("is zero without a rate and bounded otherwise", () => {
    expect(particleRate(null, "field-net")).toBe(0);
    expect(particleRate(0, "field-net")).toBe(0);
    expect(particleRate(1e9, "wan-a")).toBeLessThanOrEqual(8);
    expect(particleRate(140, "field-net")).toBeGreaterThan(particleRate(10, "field-net"));
  });
});

describe("cameras", () => {
  it("offers front, top and isometric views", () => {
    expect(Object.keys(CAMERAS).sort()).toEqual(["front", "iso", "top"]);
  });
});
