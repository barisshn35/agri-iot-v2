import { describe, expect, it } from "vitest";
import { calendar } from "./phases";

describe("calendar", () => {
  it("shows no run while idle", () => {
    const c = calendar({ phase: "idle", outageS: null, startedAt: null, endsAt: null, now: 100 });
    expect(c.stage).toBe("idle");
    expect(c.blocks.every((b) => b.state === "next")).toBe(true);
    expect(c.remaining).toBeNull();
  });

  it("marks earlier phases done, the current one with progress and the rest next", () => {
    const c = calendar({ phase: "measure", outageS: 120, startedAt: 1000, endsAt: 1600, now: 1150 });
    expect(c.stage).toBe("run");
    expect(c.blocks.map((b) => [b.phase, b.state])).toEqual([
      ["warmup", "done"], ["measure", "current"], ["outage", "next"], ["recovery", "next"], ["drain", "next"],
    ]);
    expect(c.progress).toBeCloseTo(0.25);
    expect(c.remaining).toBe(450);
  });

  it("skips outage and recovery when the run has no outage", () => {
    const c = calendar({ phase: "measure", outageS: 0, startedAt: null, endsAt: null, now: 0 });
    expect(c.blocks.filter((b) => b.state === "skipped").map((b) => b.phase)).toEqual(["outage", "recovery"]);
    expect(c.progress).toBeNull();
  });

  it("treats preparation, fleet stop and collection phases", () => {
    expect(calendar({ phase: "services", outageS: null, startedAt: null, endsAt: null, now: 0 }).stage).toBe("prepare");
    const stop = calendar({ phase: "fleet_stop", outageS: 60, startedAt: null, endsAt: null, now: 0 });
    expect(stop.blocks.find((b) => b.state === "current")!.phase).toBe("drain");
    const collect = calendar({ phase: "collect", outageS: 60, startedAt: null, endsAt: null, now: 0 });
    expect(collect.stage).toBe("collect");
    expect(collect.blocks.every((b) => b.state === "done")).toBe(true);
  });

  it("clamps progress and remaining time", () => {
    const c = calendar({ phase: "warmup", outageS: 60, startedAt: 0, endsAt: 100, now: 250 });
    expect(c.progress).toBe(1);
    expect(c.remaining).toBe(0);
  });

  it("reports an unknown phase as unknown", () => {
    expect(calendar({ phase: "unknown", outageS: null, startedAt: null, endsAt: null, now: 0 }).stage).toBe("unknown");
  });
});
