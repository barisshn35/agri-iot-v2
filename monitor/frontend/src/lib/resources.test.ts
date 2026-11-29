import { describe, expect, it } from "vitest";
import { bytes, levelOf, sortServers, sparkline, type Server } from "./resources";

const base = (vm: string, extra: Partial<Server> = {}): Server => ({
  vm, role: "fog", layer: "fog", health: "up", cpu: null, cores: null, load1: null, ram_total: null, ram_used: null, ram_pct: null,
  disk_total: null, disk_used: null, disk_pct: null, net_rx: null, net_tx: null, steal: null, offset_ms: null, uptime_s: null,
  containers: { count: 0, top: [] }, history: { cpu: [], ram_pct: [] }, flags: [], ...extra,
});

describe("levelOf", () => {
  it("returns the flag level of a metric or neutral", () => {
    const s = base("fog", { flags: [{ metric: "cpu", level: "critical" }] });
    expect(levelOf(s, "cpu")).toBe("critical");
    expect(levelOf(s, "ram_pct")).toBe("neutral");
  });
});

describe("sortServers", () => {
  it("keeps topology order by layer", () => {
    expect(sortServers([base("a"), base("b")], "layer").map((s) => s.vm)).toEqual(["a", "b"]);
  });

  it("puts down VMs, then critical, then warning first", () => {
    const list = [
      base("ok"),
      base("warm", { flags: [{ metric: "disk_pct", level: "warning" }] }),
      base("hot", { flags: [{ metric: "cpu", level: "critical" }] }),
      base("dead", { health: "down" }),
    ];
    expect(sortServers(list, "worst").map((s) => s.vm)).toEqual(["dead", "hot", "warm", "ok"]);
  });
});

describe("bytes", () => {
  it("formats gigabytes and smaller units, and a dash for nothing", () => {
    expect(bytes("en", 4e9)).toBe("4.0 GB");
    expect(bytes("tr", 4e9)).toBe("4,0 GB");
    expect(bytes("en", 512e6)).toBe("512 MB");
    expect(bytes("en", null)).toBe("—");
    expect(bytes("tr", 2.5e12)).toBe("2,5 TB");
  });
});

describe("sparkline", () => {
  it("scales points into the box and handles flat or missing data", () => {
    expect(sparkline([[0, 0], [10, 100]], 100, 20)).toBe("0,20 100,0");
    expect(sparkline([[0, 50], [10, 50]], 100, 20)).toBe("0,10 100,10");
    expect(sparkline([], 100, 20)).toBe("");
  });
});
