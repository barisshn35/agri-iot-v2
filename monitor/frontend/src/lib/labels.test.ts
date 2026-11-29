import { describe, expect, it } from "vitest";
import { runReasonLabel } from "./labels";

const t = (key: string) => `<${key}>`;

describe("runReasonLabel", () => {
  it("translates the known orchestrator reasons and drops the status prefix", () => {
    expect(runReasonLabel(t, "invalid: panel holds a broker connection during the run: {'fog': True}")).toBe("<run_reason.panel_connected>");
    expect(runReasonLabel(t, "wifi_txpower: iw dev wlp2s0 info at the end shows txpower 22.00 dBm")).toBe("<run_reason.wifi_txpower>");
  });

  it("joins several reasons once each and keeps unknown text as it is", () => {
    expect(runReasonLabel(t, "configuration not as planned: x | configuration not applied: y | fog/decision/cpu_cores")).toBe("<run_reason.config>; fog/decision/cpu_cores");
  });

  it("shows a dash for nothing", () => {
    expect(runReasonLabel(t, null)).toBe("—");
  });
});
