import { describe, expect, it } from "vitest";
import topology from "../../../app/topology.json";
import { layoutTransit, type MapInput } from "./transit";
import type { VmRow } from "../components/StatusParts";

function vms(overrides: Record<string, Partial<VmRow>> = {}): VmRow[] {
  return topology.nodes
    .filter((n) => n.kind !== "esp32")
    .map((n) => ({
      vm: n.name,
      role: n.role,
      layer: n.layer,
      health: n.kind === "hub" ? "not_provisioned" : "up",
      services: [],
      ...overrides[n.name],
    })) as VmRow[];
}

function input(partial: Partial<MapInput> = {}): MapInput {
  return { topology, vms: vms(), mode: "idle", placement: null, wanState: null, ...partial };
}

describe("layoutTransit", () => {
  it("places every node of the inventory exactly once", () => {
    const map = layoutTransit(input());
    expect(map.stations.map((s) => s.name).sort()).toEqual(topology.nodes.map((n) => n.name).sort());
    for (const s of map.stations) {
      expect(s.x).toBeGreaterThan(0);
      expect(s.x).toBeLessThan(map.width);
      expect(s.y).toBeGreaterThan(0);
      expect(s.y).toBeLessThan(map.height);
    }
  });

  it("draws every link with 0, 45 or 90 degree segments", () => {
    const map = layoutTransit(input());
    expect(map.segments.map((s) => s.id).sort()).toEqual(topology.links.map((l) => l.id).sort());
    for (const seg of map.segments) {
      for (let i = 1; i < seg.points.length; i += 1) {
        const dx = Math.abs(seg.points[i][0] - seg.points[i - 1][0]);
        const dy = Math.abs(seg.points[i][1] - seg.points[i - 1][1]);
        expect(dx === 0 || dy === 0 || Math.abs(dx - dy) < 0.001).toBe(true);
      }
    }
  });

  it("puts nothing in service while idle", () => {
    expect(layoutTransit(input()).segments.some((s) => s.inService)).toBe(false);
  });

  it("puts only the field network in service for a fog run", () => {
    const map = layoutTransit(input({ mode: "run", placement: "fog" }));
    const inService = new Set(map.segments.filter((s) => s.inService).map((s) => s.kind));
    expect(inService).toEqual(new Set(["field-net"]));
  });

  it("carries the cloud placement over both WAN links and breaks them in an outage", () => {
    const up = layoutTransit(input({ mode: "run", placement: "cloud", wanState: "up" }));
    expect(up.segments.filter((s) => s.kind === "wan-a" || s.kind === "wan-b").every((s) => s.inService && !s.broken)).toBe(true);
    const down = layoutTransit(input({ mode: "run", placement: "cloud", wanState: "down" }));
    expect(down.segments.filter((s) => s.kind === "wan-a" || s.kind === "wan-b").every((s) => s.broken)).toBe(true);
  });

  it("marks interchanges and lists services that are down", () => {
    const rows = vms({ fog: { services: [{ job: "decision", state: "down", expected: true }, { job: "gateway", state: "running", expected: true }] } });
    const map = layoutTransit(input({ vms: rows, mode: "run", placement: "fog" }));
    const fog = map.stations.find((s) => s.name === "fog")!;
    expect(fog.interchange).toBe(true);
    expect(fog.down).toEqual(["decision"]);
    expect(map.stations.find((s) => s.name === "router")!.interchange).toBe(true);
    expect(map.stations.find((s) => s.name === "cloud")!.interchange).toBe(false);
  });

  it("follows the edge count of the inventory", () => {
    const extra = {
      ...topology,
      nodes: [...topology.nodes, { name: "edge3", role: "edge", kind: "vm", layer: "edge", mgmt_ip: "10.20.0.23", addresses: {} }],
      links: [...topology.links, { id: "field-net:edge3", kind: "field-net", a: "edge3", b: "fog" }],
    };
    const map = layoutTransit(input({ topology: extra }));
    const edges = map.stations.filter((s) => s.role === "edge");
    expect(edges).toHaveLength(3);
    expect(new Set(edges.map((s) => s.y)).size).toBe(3);
  });

  it("gives the hub its provisioning state and the field nodes a neutral one", () => {
    const map = layoutTransit(input());
    expect(map.stations.find((s) => s.name === "hub")!.health).toBe("not_provisioned");
    expect(map.stations.find((s) => s.name === "n1")!.health).toBe("field");
  });
});
