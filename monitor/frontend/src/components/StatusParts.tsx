import { useI18n } from "../i18n";
import { alertLabel, healthLabel, jobLabel, serviceLabel, whyLabel } from "../lib/labels";
import { Icon, Mono, StatusBadge, type IconName, type Status } from "./ui";

export type Health = "up" | "down" | "unknown" | "not_provisioned" | "unreachable" | "absent";
export type ServiceState = "running" | "standby" | "down" | "unknown";
export type Mode = "idle" | "run" | "transition" | "unknown";

export interface ServiceRow { job: string; state: ServiceState; expected: boolean }
export interface VmRow { vm: string; role: string; layer: string; health: Health; services: ServiceRow[] }
export interface StatusAlert {
  vm: string;
  code: "node_down" | "service_down" | "rule";
  severity: string;
  source: "panel" | "rule";
  job?: string;
  name?: string;
}
export interface AlertGroup { vm: string; severity: string; alerts: StatusAlert[] }
export interface TopologyNode { name: string; role: string; kind: "vm" | "hub" | "esp32"; layer: string }
export interface StatusResp {
  available: boolean;
  error?: string;
  rules_available: boolean;
  mode: Mode;
  phase: string;
  placement: string | null;
  hub: { name: string; state: Health };
  vms: VmRow[];
  alerts: StatusAlert[];
  groups: AlertGroup[];
  counts: { unexpected: number; standby: number };
  run: { run_id: string | null; profile: string | null; wan_state: string | null; stale: boolean };
  topology: { layers: string[]; nodes: TopologyNode[] };
  ts: number;
}

export const HEALTH_TONE: Record<Health, Status> = {
  up: "good", down: "critical", unknown: "neutral", not_provisioned: "neutral", unreachable: "warning", absent: "neutral",
};
const HEALTH_ICON: Record<Health, IconName> = {
  up: "check", down: "x", unknown: "clock", not_provisioned: "clock", unreachable: "wifiOff", absent: "clock",
};
const SERVICE_TONE: Record<ServiceState, Status> = { running: "good", standby: "neutral", down: "critical", unknown: "neutral" };
const SERVICE_ICON: Record<ServiceState, IconName> = { running: "check", standby: "clock", down: "x", unknown: "clock" };

function tone(severity: string): Status {
  return severity === "critical" ? "critical" : severity === "warning" ? "warning" : "neutral";
}

export function HealthBadge({ health }: { health: Health }) {
  const { t } = useI18n();
  return <StatusBadge status={HEALTH_TONE[health]} icon={HEALTH_ICON[health]} label={healthLabel(t, health)} />;
}

export function ServiceChip({ service }: { service: ServiceRow }) {
  const { t } = useI18n();
  return (
    <StatusBadge
      status={SERVICE_TONE[service.state]}
      icon={SERVICE_ICON[service.state]}
      label={`${jobLabel(t, service.job)} · ${serviceLabel(t, service.state)}`}
    />
  );
}

function AlertLine({ alert, mode }: { alert: StatusAlert; mode: Mode }) {
  const { t } = useI18n();
  let title: string;
  let why: string | null;
  if (alert.code === "node_down") {
    title = t("status.node_down");
    why = whyLabel(t, mode === "run" ? "node_down_run" : "node_down");
  } else if (alert.code === "service_down") {
    title = t("status.service_down", { job: jobLabel(t, alert.job) });
    why = whyLabel(t, alert.job);
  } else {
    title = alertLabel(t, alert.name);
    why = whyLabel(t, alert.name);
  }
  return (
    <li className="flex flex-col gap-0.5">
      <span className="flex flex-wrap items-center gap-2">
        <StatusBadge status={tone(alert.severity)} label={title} />
        {alert.source === "rule" && <span className="text-xs text-muted">{t("status.rule_on")}</span>}
      </span>
      {why && why !== alert.job && why !== alert.name && <span className="text-sm text-ink-2">{why}</span>}
    </li>
  );
}

export function StatusBand({ data }: { data: StatusResp | null }) {
  const { t } = useI18n();
  if (!data) return null;
  if (!data.available) {
    return (
      <section aria-label={t("alerts.title")} role="status" className="rounded-lg bg-surface-2 px-3 py-2.5 text-sm text-ink-2">
        {t("alerts.unavailable")}
      </section>
    );
  }
  const standby = data.counts.standby > 0 ? t("alerts.standby", { count: data.counts.standby }) : null;
  if (data.groups.length === 0) {
    return (
      <section aria-label={t("alerts.title")} className="flex flex-wrap items-center gap-3 rounded-lg bg-surface-2 px-3 py-2.5 text-sm">
        <StatusBadge status="good" label={t("alerts.none")} />
        {standby && <span className="text-ink-2">{standby}</span>}
        {!data.rules_available && <span className="text-ink-2">{t("alerts.rules_unavailable")}</span>}
      </section>
    );
  }
  const worst = tone(data.groups[0].severity);
  return (
    <section
      aria-label={t("alerts.title")}
      className={`rounded-lg border border-line-strong px-3 py-3 ${worst === "critical" ? "bg-critical-soft" : worst === "warning" ? "bg-warning-soft" : "bg-surface-2"}`}
    >
      <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">
          <Icon name="alert" size={16} className={worst === "critical" ? "text-critical" : "text-warning"} />
          {t("alerts.active", { count: data.counts.unexpected })}
        </h2>
        {standby && <span className="text-sm text-ink-2">{standby}</span>}
      </div>
      <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {data.groups.map((group) => (
          <li key={group.vm} className="min-w-0 rounded-lg border border-line bg-surface px-3 py-2.5">
            <h3 className="mb-2 flex items-center gap-2 font-medium text-ink">
              <Icon name="server" size={16} className="shrink-0 text-ink-2" />
              {group.vm === "testbed" ? t("status.testbed") : <Mono>{group.vm}</Mono>}
            </h3>
            <ul className="flex flex-col gap-2">
              {group.alerts.map((alert) => (
                <AlertLine key={`${alert.code}-${alert.job ?? ""}-${alert.name ?? ""}`} alert={alert} mode={data.mode} />
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </section>
  );
}
