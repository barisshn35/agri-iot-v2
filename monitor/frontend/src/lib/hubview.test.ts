import { describe, expect, it } from "vitest";
import { hubView } from "./hubview";

describe("hubView", () => {
  it("shows an unprovisioned hub as one neutral badge, a grey tunnel and no cross", () => {
    const v = hubView({ state: "not_provisioned", tunnel: null, broker: null, nodewatch: null });
    expect(v.badges).toEqual([{ key: "fieldboard.hub_not_provisioned", tone: "neutral" }]);
    expect(v.tunnel).toBe("idle");
    expect(v.cross).toBe(false);
    expect(v.ring).toBe("muted");
    expect(v.badges.some((b) => b.tone === "critical")).toBe(false);
  });

  it("keeps the red view for an unreachable hub", () => {
    const v = hubView({ state: "unreachable", tunnel: false, broker: false, nodewatch: false });
    expect(v.badges.map((b) => b.tone)).toEqual(["critical", "critical", "critical"]);
    expect(v.tunnel).toBe("down");
    expect(v.cross).toBe(true);
    expect(v.ring).toBe("warning");
  });

  it("reports each target when the hub is up", () => {
    const v = hubView({ state: "up", tunnel: true, broker: true, nodewatch: false });
    expect(v.badges).toEqual([
      { key: "fieldboard.tunnel_up", tone: "good" },
      { key: "fieldboard.broker_up", tone: "good" },
      { key: "fieldboard.nodewatch_down", tone: "critical" },
    ]);
    expect(v.tunnel).toBe("up");
    expect(v.cross).toBe(false);
    expect(v.ring).toBe("ok");
  });

  it("is neutral when the state is unknown", () => {
    const v = hubView({ state: null, tunnel: null, broker: null, nodewatch: null });
    expect(v.badges).toEqual([{ key: "fieldboard.unknown", tone: "neutral" }]);
    expect(v.tunnel).toBe("idle");
    expect(v.cross).toBe(false);
  });
});
