import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { I18nProvider } from "../i18n";
import { refreshAllowed } from "../lib/time";
import type { RunCurrent } from "./RunParts";
import { ProgressBands, StepTimeline, operatorLabel, type Step } from "./RunProgress";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement | null = null;

function render(node: React.ReactNode): HTMLElement {
  host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(<I18nProvider>{node}</I18nProvider>));
  return host;
}

afterEach(() => {
  host?.remove();
  host = null;
});

function current(extra: Partial<RunCurrent>): RunCurrent {
  return {
    phase: "measure", active: true, stale: false, problem: null, run_id: "f1-fog-tls0-k00", family: "f1", round: 1,
    condition: { arch: "fog", profile: null, devices: null, outage_s: null, store_forward: null },
    phase_started_at: 0, phase_ends_at: 100, phase_remaining_s: 50, done: 1, total: 27, eta_s: 1000, placement: "fog", profile: null,
    wan_state: "up", updated_at: 0, broker_gate: { connected: false, allowed: false, brokers: {} }, ...extra,
  } as RunCurrent;
}

describe("refresh floor", () => {
  it("keeps long ranges at five minutes or off", () => {
    expect(refreshAllowed("90d", "10s")).toBe(false);
    expect(refreshAllowed("90d", "5m")).toBe(true);
    expect(refreshAllowed("90d", "off")).toBe(true);
    expect(refreshAllowed("1h", "5s")).toBe(true);
  });
});

describe("operator prompts", () => {
  it("translates the known prompts and keeps unknown text", () => {
    const t = (key: string) => `<${key}>`;
    expect(operatorLabel(t, "Cut the power of N2 and press Enter at the same moment. It stays off for 120 s")).toBe("<operator.cut_n2>");
    expect(operatorLabel(t, "The weak block is over. Move N1 back to its normal position, then press Enter")).toBe("<operator.n1_back>");
    expect(operatorLabel(t, "Hub battery: the hub battery is Charging, not Discharging: unplug the charger. Press Enter to check again")).toBe("<operator.hub_battery>");
    expect(operatorLabel(t, "something new")).toBe("something new");
  });
});

describe("progress bands", () => {
  it("shows a warning band while the operator is awaited and a red band on an error", () => {
    const view = render(<ProgressBands now={142} current={current({ progress: { available: true, operator: { text: "Cut the power of N2", since: 100 },
      last_error: { kind: "campaign", message: "fault.sh could not restore the wan fault, exit 4", at: 140 } } })} />);
    const alerts = view.querySelectorAll("[role=alert]");
    expect(alerts.length).toBe(2);
    expect(alerts[0].className).toContain("border-warning");
    expect(alerts[0].textContent).toContain("0:42");
    expect(alerts[1].className).toContain("border-critical");
    expect(alerts[1].textContent).toContain("exit 4");
  });

  it("shows nothing for a healthy run", () => {
    const view = render(<ProgressBands now={10} current={current({ progress: { available: true, operator: null, last_error: null } })} />);
    expect(view.querySelectorAll("[role=alert]").length).toBe(0);
  });

  it("turns red when the orchestrator stopped writing", () => {
    const view = render(<ProgressBands now={10} current={current({ stale: true })} />);
    expect(view.querySelector("[role=alert]")?.className).toContain("border-critical");
  });
});

describe("step timeline", () => {
  it("marks the running step and shows the failure detail", () => {
    const steps: Step[] = [
      { name: "services", status: "done", started_at: 0, duration_s: 90, detail: "" },
      { name: "capture", status: "fail", started_at: 90, duration_s: 31, detail: "wifi_txpower: iw refused" },
      { name: "warmup", status: "skipped", started_at: null, duration_s: null, detail: "" },
    ];
    const view = render(<StepTimeline steps={steps} title="Steps" />);
    const items = view.querySelectorAll("li");
    expect(items.length).toBe(3);
    expect(items[1].textContent).toContain("Wi-Fi transmit power not applied or not kept");
    expect(items[2].textContent).not.toContain("Wi-Fi");
  });
});
