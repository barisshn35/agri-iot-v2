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
  code: "node_down" | "service_down" | "profile_mismatch" | "rule";
  severity: string;
  source: "panel" | "rule";
  job?: string;
  name?: string;
  expected?: string;
  actual?: string;
}
export interface AlertGroup { vm: string; severity: string; alerts: StatusAlert[] }
export interface TopologyNode { name: string; role: string; kind: string; layer: string }
export interface TopologyLink { id: string; kind: string; a: string; b: string }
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
  run: {
    run_id: string | null;
    profile: string | null;
    wan_state: string | null;
    stale: boolean;
    done: number | null;
    total: number | null;
    phase_started_at: number | null;
    phase_ends_at: number | null;
    condition: { outage_s: number | null } | null;
  };
  topology: { layers: string[]; nodes: TopologyNode[]; links: TopologyLink[] };
  rates?: { "field-net": number | null; "wan-a": number | null; "wan-b": number | null; brokers: Record<string, number> };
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
      label={`${jobLabel(t, service.job)} ∙ ${serviceLabel(t, service.state)}`}
    />
  );
}

function Notice({ alert, mode }: { alert: StatusAlert; mode: Mode }) {
  const { t } = useI18n();
  let title: string;
  let why: string;
  if (alert.code === "node_down") {
    title = t("status.node_down");
    why = whyLabel(t, mode === "run" ? "node_down_run" : "node_down");
  } else if (alert.code === "service_down") {
    title = t("status.service_down", { job: jobLabel(t, alert.job) });
    why = whyLabel(t, alert.job);
  } else if (alert.code === "profile_mismatch") {
    title = t("status.profile_mismatch", { expected: alert.expected ?? "", actual: alert.actual ?? "" });
    why = whyLabel(t, "profile_mismatch");
  } else {
    title = alertLabel(t, alert.name);
    why = whyLabel(t, alert.name);
  }
  const label = alert.severity === "critical" ? t("severity.critical") : alert.severity === "warning" ? t("severity.warning") : t("severity.info");
  return (
    <li className="flex flex-col gap-1">
      <span className="flex flex-wrap items-center gap-2">
        <StatusBadge status={tone(alert.severity)} label={label} />
        {alert.source === "rule" && <span className="text-xs text-muted">{t("status.rule_on")}</span>}
      </span>
      <span className="font-semibold text-ink">{title}</span>
      {why !== alert.job && why !== alert.name && <span className="text-sm text-ink-2">{why}</span>}
    </li>
  );
}

export function ServiceNotices({ data }: { data: StatusResp | null }) {
  const { t } = useI18n();
  const count = data?.available ? data.counts.unexpected : 0;
  return (
    <section aria-labelledby="notices-title" className="flex min-w-0 flex-col rounded-xl border border-line bg-surface">
      <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
        <h2 id="notices-title" className="font-semibold text-ink">{t("alerts.title")}</h2>
        {count > 0 && (
          <span className="rounded-full bg-critical px-2.5 py-0.5 text-sm font-semibold text-on-critical">{t("alerts.active", { count })}</span>
        )}
      </header>
      {!data ? null : !data.available ? (
        <p role="status" className="px-4 py-4 text-sm text-ink-2">{t("alerts.unavailable")}</p>
      ) : data.groups.length === 0 ? (
        <div className="flex flex-col gap-2 px-4 py-4">
          <StatusBadge status="good" label={t("alerts.none")} />
          {data.counts.standby > 0 && <p className="text-sm text-ink-2">{t("alerts.standby", { count: data.counts.standby })}</p>}
          {data.hub.state === "not_provisioned" && <p className="text-sm text-ink-2">{t("alerts.hub_not_provisioned")}</p>}
          {!data.rules_available && <p className="text-sm text-ink-2">{t("alerts.rules_unavailable")}</p>}
        </div>
      ) : (
        <>
          <ol className="divide-y divide-line">
            {data.groups.map((group) => (
              <li key={group.vm} className="px-4 py-3">
                <h3 className="mb-2 flex items-center gap-2 text-ink">
                  <Icon name="server" size={16} className="shrink-0 text-ink-2" />
                  {group.vm === "testbed" ? <span className="font-semibold">{t("status.testbed")}</span> : <Mono>{group.vm}</Mono>}
                </h3>
                <ul className="flex flex-col gap-3">
                  {group.alerts.map((alert) => (
                    <Notice key={`${alert.code}-${alert.job ?? ""}-${alert.name ?? ""}`} alert={alert} mode={data.mode} />
                  ))}
                </ul>
              </li>
            ))}
          </ol>
          {(data.counts.standby > 0 || data.hub.state === "not_provisioned") && (
            <div className="mt-auto flex flex-col gap-1 border-t border-line px-4 py-3 text-sm text-ink-2">
              {data.counts.standby > 0 && <p>{t("alerts.standby", { count: data.counts.standby })}</p>}
              {data.hub.state === "not_provisioned" && <p>{t("alerts.hub_not_provisioned")}</p>}
            </div>
          )}
        </>
      )}
    </section>
  );
}
