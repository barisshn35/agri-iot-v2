export interface HubLive {
  state: "up" | "unreachable" | "not_provisioned" | "absent" | null;
  tunnel: boolean | null;
  broker: boolean | null;
  nodewatch: boolean | null;
}

export interface HubView {
  badges: { key: string; tone: "good" | "critical" | "neutral" }[];
  tunnel: "up" | "down" | "idle";
  cross: boolean;
  ring: "ok" | "warning" | "muted";
}

function badge(ok: boolean | null, up: string, down: string): HubView["badges"][number] {
  if (ok === null) return { key: "fieldboard.unknown", tone: "neutral" };
  return ok ? { key: up, tone: "good" } : { key: down, tone: "critical" };
}

export function hubView(hub: HubLive): HubView {
  if (hub.state === "up" || hub.state === "unreachable") {
    return {
      badges: [
        badge(hub.tunnel, "fieldboard.tunnel_up", "fieldboard.tunnel_down"),
        badge(hub.broker, "fieldboard.broker_up", "fieldboard.broker_down"),
        badge(hub.nodewatch, "fieldboard.nodewatch_up", "fieldboard.nodewatch_down"),
      ],
      tunnel: hub.state === "up" ? "up" : "down",
      cross: hub.state === "unreachable",
      ring: hub.state === "up" ? "ok" : "warning",
    };
  }
  if (hub.state === "not_provisioned") {
    return { badges: [{ key: "fieldboard.hub_not_provisioned", tone: "neutral" }], tunnel: "idle", cross: false, ring: "muted" };
  }
  return { badges: [{ key: "fieldboard.unknown", tone: "neutral" }], tunnel: "idle", cross: false, ring: "muted" };
}
