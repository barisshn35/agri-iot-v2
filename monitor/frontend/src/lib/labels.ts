import type { T } from "../i18n";

const ARCH: Record<string, string> = { edge: "arch.edge", fog: "arch.fog", cloud: "arch.cloud", all: "arch.all" };
const RANGE: Record<string, string> = {
  "5m": "range.5m", "15m": "range.15m", "30m": "range.30m", "1h": "range.1h", "3h": "range.3h",
  "6h": "range.6h", "12h": "range.12h", "24h": "range.24h", "2d": "range.2d", "7d": "range.7d",
  "30d": "range.30d", "90d": "range.90d", "365d": "range.365d",
};
const REFRESH: Record<string, string> = {
  off: "refresh.off", "5s": "refresh.5s", "10s": "refresh.10s", "30s": "refresh.30s", "1m": "refresh.1m",
  "5m": "refresh.5m", "15m": "refresh.15m", "30m": "refresh.30m", "1h": "refresh.1h",
};
const ACTION: Record<string, string> = { open: "valve.open", close: "valve.close" };
const REASON: Record<string, string> = { threshold: "reason.threshold" };
const PHASE: Record<string, string> = {
  idle: "phase.idle", unknown: "phase.unknown", versions: "phase.versions", profile: "phase.profile", reset: "phase.reset",
  services: "phase.services", capture: "phase.capture", fleet: "phase.fleet", warmup: "phase.warmup", measure: "phase.measure",
  window: "phase.measure", outage: "phase.outage", recovery: "phase.recovery", fleet_stop: "phase.fleet_stop", drain: "phase.drain", capture_stop: "phase.capture_stop", collect: "phase.collect",
  firmware: "phase.firmware", teardown: "phase.teardown",
};
const RUN_STATUS: Record<string, string> = {
  ok: "run_status.valid", invalid: "run_status.invalid", incomplete: "run_status.incomplete", failed: "run_status.failed",
  interrupted: "run_status.interrupted", running: "run_status.running",
};
const ALERT: Record<string, string> = {
  TargetDown: "alert.TargetDown", PlacementServiceDown: "alert.PlacementServiceDown", DiskAbove85: "alert.DiskAbove85",
  ClockOffsetHigh: "alert.ClockOffsetHigh", ClockOffsetHighDuringMeasure: "alert.ClockOffsetHighDuringMeasure",
  BrokerDown: "alert.BrokerDown", QueueGrowingWithWanUp: "alert.QueueGrowingWithWanUp",
  NoResultsDuringMeasure: "alert.NoResultsDuringMeasure", CpuStealHigh: "alert.CpuStealHigh", FieldHeartbeatLost: "alert.FieldHeartbeatLost",
};
const WHY: Record<string, string> = {
  node_down: "why.node_down", node_down_run: "why.node_down_run", decision: "why.decision", gateway: "why.gateway",
  vsensors: "why.vsensors", DiskAbove85: "why.DiskAbove85", ClockOffsetHigh: "why.ClockOffsetHigh",
  ClockOffsetHighDuringMeasure: "why.ClockOffsetHighDuringMeasure", BrokerDown: "why.BrokerDown",
  QueueGrowingWithWanUp: "why.QueueGrowingWithWanUp", NoResultsDuringMeasure: "why.NoResultsDuringMeasure",
  CpuStealHigh: "why.CpuStealHigh", FieldHeartbeatLost: "why.FieldHeartbeatLost", profile_mismatch: "why.profile_mismatch",
};
const HEALTH: Record<string, string> = {
  up: "health.up", down: "health.down", unknown: "health.unknown", not_provisioned: "health.not_provisioned",
  unreachable: "health.unreachable", absent: "health.absent",
};
const SERVICE: Record<string, string> = {
  running: "service.running", standby: "service.standby", down: "service.down", unknown: "service.unknown",
};
const JOB: Record<string, string> = {
  decision: "job.decision", gateway: "job.gateway", vsensors: "job.vsensors", cadvisor: "job.cadvisor",
  "mosquitto-exporter": "job.mosquitto-exporter", nodewatch: "job.nodewatch",
};
const MODE: Record<string, string> = {
  idle: "status.mode_idle", run: "status.mode_run", transition: "status.mode_transition", unknown: "status.mode_unknown",
};
const NODE_EVENT: Record<string, string> ={ node_lost: "node_event.node_lost", node_back: "node_event.node_back" };
const BROKER: Record<string, string> = { fog: "broker.fog", cloud: "broker.cloud", hub: "broker.hub" };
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
    if (code === null || code === undefined) return "—";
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
export const phaseLabel = make(PHASE);
export const runStatusLabel = make(RUN_STATUS);
export const alertLabel = make(ALERT);
export const whyLabel = make(WHY);
export const healthLabel = make(HEALTH);
export const serviceLabel = make(SERVICE);
export const jobLabel = make(JOB);
export const modeLabel = make(MODE);
export const brokerLabel = make(BROKER);
export const wanLabel = make(WAN);
export const sourceLabel = make(SOURCE);
export const rejectLabel = make(REJECT);
export const tableLabel = make(TABLE);

const RUN_REASONS: [string, string][] = [
  ["panel holds a broker connection", "run_reason.panel_connected"],
  ["broker connection open at warm-up end", "run_reason.panel_connected"],
  ["panel state unreachable", "run_reason.panel_unreachable"],
  ["clock above", "run_reason.clock"],
  ["store-and-forward setting not verified", "run_reason.store_forward"],
  ["anomaly mode check failed", "run_reason.anomaly_mode"],
  ["upstream sync check failed", "run_reason.sync"],
  ["configuration not", "run_reason.config"],
  ["node-config.sh gave no cfg", "run_reason.config"],
  ["firmware not as planned", "run_reason.firmware"],
  ["wifi_txpower", "run_reason.wifi_txpower"],
  ["messages of another run", "run_reason.foreign"],
  ["network profile not as planned", "run_reason.profile"],
  ["broker sessions not empty", "run_reason.sessions"],
  ["infrastructure not running", "run_reason.infra"],
  ["placement check", "run_reason.placement"],
  ["fault.sh", "run_reason.fault_script"],
  ["outage.sh", "run_reason.fault_script"],
  ["stopped by the operator", "run_reason.stopped"],
];
const STATUS_PREFIX = /^(invalid|failed|interrupted|incomplete): ?/i;

export function runReasonLabel(t: T, raw: string | null | undefined): string {
  if (!raw) return "—";
  const parts = raw.split(" | ").map((part) => {
    const text = part.replace(STATUS_PREFIX, "");
    const hit = RUN_REASONS.find(([prefix]) => text.startsWith(prefix));
    return hit ? t(hit[1]) : text;
  });
  return [...new Set(parts)].join("; ");
}
