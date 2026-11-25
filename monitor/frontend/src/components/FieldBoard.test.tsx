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

function renderDevices(n1: FieldDevice, n2: FieldDevice): HTMLElement {
  host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const value = { ...data({ state: "up", tunnel: true, broker: true, nodewatch: true }), devices: { n1, n2 } };
  act(() => root.render(<I18nProvider><FieldBoard data={value} /></I18nProvider>));
  return host;
}

const beat = { node: "n1", ts: 990, wan_state: "up", queue_len: 0, stale: false, lost: false, uptime_s: 40, buffer_len: 0, wifi_rssi: -55 };
const reading = { ts: 995, arch: "fog", soil_moisture: 20, temp_c: null, humidity: null, soil_moisture_30: 39, soil_temp_c: 21, pressure_hpa: null, lux: null, rain: null };

describe("Node cards", () => {
  it("show the stimulus badge, the real probe and the config id", () => {
    const page = renderDevices(
      { ...empty, heartbeat: { ...beat, cfg: "3f9a1c0e7b2d" }, reading: { ...reading, stimulus: true, probe_moisture: 41.5 }, last_seen: 995 },
      { ...empty, heartbeat: { ...beat, node: "n2", cfg: "0123456789ab" }, last_seen: 990 },
    );
    const n1 = page.querySelector("section[aria-label='n1']") as HTMLElement;
    const n2 = page.querySelector("section[aria-label='n2']") as HTMLElement;
    expect(n1.querySelector("[data-testid='stimulus']")?.textContent).toBe("stimulus");
    expect(n1.querySelector("[data-testid='config']")?.textContent).toBe("3f9a1c0e7b2d");
    expect(n1.textContent).toContain("Probe 10 cm (real)");
    expect(n1.textContent).toContain("41.5 %");
    expect(n2.querySelector("[data-testid='stimulus']")?.textContent).toBe("—");
    expect(n2.querySelector("[data-testid='config']")?.textContent).toBe("0123456789ab");
  });

  it("show a dash without stimulus or config id", () => {
    const page = renderDevices({ ...empty, heartbeat: beat, reading, last_seen: 995 }, empty);
    for (const name of ["n1", "n2"]) {
      const card = page.querySelector(`section[aria-label='${name}']`) as HTMLElement;
      expect(card.querySelector("[data-testid='stimulus']")?.textContent).toBe("—");
      expect(card.querySelector("[data-testid='config']")?.textContent).toBe("—");
    }
    expect(page.textContent).not.toContain("Probe 10 cm (real)");
  });
});
