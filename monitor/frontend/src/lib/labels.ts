import type { T } from "../i18n";

const ARCH: Record<string, string> = { edge: "arch.edge", fog: "arch.fog", cloud: "arch.cloud", all: "arch.all" };
const RANGE: Record<string, string> = {
  "5m": "range.5m", "15m": "range.15m", "30m": "range.30m", "1h": "range.1h", "3h": "range.3h",
  "6h": "range.6h", "12h": "range.12h", "24h": "range.24h", "2d": "range.2d", "7d": "range.7d",
};
const REFRESH: Record<string, string> = {
  off: "refresh.off", "5s": "refresh.5s", "10s": "refresh.10s", "30s": "refresh.30s", "1m": "refresh.1m",
  "5m": "refresh.5m", "15m": "refresh.15m", "30m": "refresh.30m", "1h": "refresh.1h",
};
const ACTION: Record<string, string> = { open: "valve.open", close: "valve.close" };
const REASON: Record<string, string> = { threshold: "reason.threshold" };
const NODE_EVENT: Record<string, string> = { node_lost: "node_event.node_lost", node_back: "node_event.node_back" };
const BROKER: Record<string, string> = { fog: "broker.fog", cloud: "broker.cloud" };
const WAN: Record<string, string> = { up: "wan.up", down: "wan.down" };
const SOURCE: Record<string, string> = { esp32: "source.esp32", virtual: "source.virtual" };
const REJECT: Record<string, string> = {
  bad_topic: "reject.bad_topic",
  too_large: "reject.too_large",
  bad_json: "reject.bad_json",
  not_object: "reject.not_object",
  missing_field: "reject.missing_field",
  unknown_field: "reject.unknown_field",
  bad_field: "reject.bad_field",
  future_ts: "reject.future_ts",
  id_mismatch: "reject.id_mismatch",
  negative_latency: "reject.negative_latency",
  storage_error: "reject.storage_error",
};
const TABLE: Record<string, string> = {
  messages: "tables.messages",
  sensor_readings: "tables.sensor_readings",
  actuator_events: "tables.actuator_events",
  commands: "tables.commands",
  anomalies: "tables.anomalies",
  power_readings: "tables.power_readings",
  node_status: "tables.node_status",
};

function make(map: Record<string, string>) {
  return (t: T, code: string | null | undefined): string => {
    if (code === null || code === undefined) return "–";
    const key = map[code];
    return key ? t(key) : code;
  };
}

export const archLabel = make(ARCH);
export const rangeLabel = make(RANGE);
export const refreshLabel = make(REFRESH);
export const actionLabel = make(ACTION);
export const reasonLabel = make(REASON);
export const nodeEventLabel = make(NODE_EVENT);
export const brokerLabel = make(BROKER);
export const wanLabel = make(WAN);
export const sourceLabel = make(SOURCE);
export const rejectLabel = make(REJECT);
export const tableLabel = make(TABLE);
