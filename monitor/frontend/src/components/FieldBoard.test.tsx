import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { I18nProvider } from "../i18n";
import type { HubLive } from "../lib/hubview";
import { FieldBoard, type FieldDevice, type FieldNodes } from "./FieldBoard";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const empty: FieldDevice = { heartbeat: null, reading: null, valve: null, power: null, last_seen: null };

function data(hub: HubLive): FieldNodes {
  return {
    devices: { n1: empty, n2: empty },
    hub: { mode: null, tls: null, wan_state: null, status_ts: null, stale: null, faults: [] },
    live: { available: true, nodewatch: {}, hub },
    stale_after: 60,
    ts: 1000,
  };
}

let host: HTMLDivElement | null = null;

function render(hub: HubLive): HTMLElement {
  host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(<I18nProvider><FieldBoard data={data(hub)} /></I18nProvider>));
  return host.querySelector("section[aria-labelledby='field-strip']") as HTMLElement;
}

afterEach(() => {
  host?.remove();
  host = null;
});

describe("Field line", () => {
  it("has nothing red while the hub is not provisioned", () => {
    const line = render({ state: "not_provisioned", tunnel: null, broker: null, nodewatch: null });
    expect(line.outerHTML).not.toContain("var(--critical)");
    expect(line.querySelector(".bg-critical-soft")).toBeNull();
    expect(line.textContent).toContain("Hub not provisioned");
    expect(line.textContent).not.toContain("tunnel down");
  });

  it("shows the red tunnel, cross and badges when the hub is unreachable", () => {
    const line = render({ state: "unreachable", tunnel: false, broker: false, nodewatch: false });
    expect(line.outerHTML).toContain("var(--critical)");
    expect(line.querySelectorAll(".bg-critical-soft").length).toBe(3);
    expect(line.textContent).toContain("WireGuard tunnel down");
  });

  it("reports each target when the hub is up", () => {
    const line = render({ state: "up", tunnel: true, broker: true, nodewatch: false });
    expect(line.querySelectorAll(".bg-good-soft").length).toBe(2);
    expect(line.querySelectorAll(".bg-critical-soft").length).toBe(1);
    expect(line.textContent).toContain("Nodewatch down");
  });
});
