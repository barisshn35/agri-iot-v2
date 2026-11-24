import { act, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import topology from "../../../app/topology.json";
import { I18nProvider } from "../i18n";
import { ThemeProvider } from "../lib/theme";
import { TimeProvider } from "../lib/time";
import { Network3D } from "./Network3D";
import type { StatusResp } from "./StatusParts";
import type { Topology3DProps } from "./Topology3D";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
Object.defineProperty(window, "matchMedia", {
  configurable: true,
  value: () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }),
});

const data = {
  available: true, rules_available: true, mode: "idle", phase: "idle", placement: null,
  hub: { name: "hub", state: "not_provisioned" },
  vms: topology.nodes.filter((n) => n.kind !== "esp32").map((n) => ({ vm: n.name, role: n.role, layer: n.layer, health: "up", services: [] })),
  alerts: [], groups: [], counts: { unexpected: 0, standby: 0 },
  run: { run_id: null, profile: null, wan_state: null, stale: false, done: null, total: null, phase_started_at: null, phase_ends_at: null, condition: null },
  rates: { "field-net": null, "wan-a": null, "wan-b": null, brokers: {} },
  topology, ts: 0,
} as unknown as StatusResp;

let host: HTMLDivElement | null = null;

function mount(node: React.ReactNode) {
  host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => {
    root.render(<I18nProvider><ThemeProvider><TimeProvider>{node}</TimeProvider></ThemeProvider></I18nProvider>);
  });
  return root;
}

afterEach(() => {
  host?.remove();
  host = null;
});

describe("Network3D fallback", () => {
  it("asks for the 2D map when the 3D bundle cannot be loaded", async () => {
    const onFallback = vi.fn();
    const root = mount(<Network3D data={data} still={false} loader={() => Promise.reject(new Error("chunk"))} onFallback={onFallback} />);
    await act(async () => { await Promise.resolve(); });
    expect(onFallback).toHaveBeenCalledTimes(1);
    act(() => root.unmount());
  });

  it("asks for the 2D map when the WebGL scene reports an error", async () => {
    const onFallback = vi.fn();
    function Broken({ onError }: Topology3DProps) {
      useEffect(() => { onError(); }, [onError]);
      return null;
    }
    const root = mount(<Network3D data={data} still={false} loader={() => Promise.resolve({ default: Broken })} onFallback={onFallback} />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(onFallback).toHaveBeenCalled();
    act(() => root.unmount());
  });

  it("lists every station as a keyboard-reachable button", async () => {
    const root = mount(<Network3D data={data} still={false} loader={() => new Promise(() => undefined)} onFallback={() => undefined} />);
    const buttons = Array.from(host!.querySelectorAll("nav button")).map((b) => b.textContent);
    expect(buttons.sort()).toEqual(topology.nodes.map((n) => n.name).sort());
    act(() => root.unmount());
  });
});
