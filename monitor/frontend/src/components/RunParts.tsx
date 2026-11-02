import { useI18n } from "../i18n";
import { fmtDateTime } from "../lib/format";
import { alertLabel, phaseLabel } from "../lib/labels";
import { useApi } from "../lib/time";
import { Icon, Mono, StatusBadge } from "./ui";

export interface RunCurrent {
  phase: string;
  active: boolean;
  stale: boolean;
  problem: string | null;
  run_id: string | null;
  family: string | null;
  condition: { arch: string | null; profile: string | null; devices: number | null; outage_s: number | null; store_forward: boolean | null };
  round: number | null;
  phase_started_at: number | null;
  phase_ends_at: number | null;
  phase_remaining_s: number | null;
  done: number | null;
  total: number | null;
  eta_s: number | null;
  placement: string | null;
  profile: string | null;
  wan_state: string | null;
  updated_at: number | null;
  broker_gate: { connected: boolean; allowed: boolean; brokers: Record<string, boolean> };
}

interface AlertRow { name: string; severity: string; state: string; active_at: string; subject: string }
interface AlertsResp { available: boolean; alerts: AlertRow[] }

export function IndicativeNote() {
  const { t } = useI18n();
  return <span>{t("run.indicative")}</span>;
}

export function RunStateNote({ current }: { current: RunCurrent | null }) {
  const { t, locale } = useI18n();
  if (!current || !current.active) return null;
  const stale = current.stale || current.problem !== null;
  return (
    <div role="status" className={`flex items-start gap-2 rounded-lg px-3 py-2.5 text-sm text-ink ${stale ? "bg-critical-soft" : "bg-surface-2"}`}>
      <Icon name={stale ? "alert" : "clock"} size={18} className={`mt-0.5 shrink-0 ${stale ? "text-critical" : "text-ink-2"}`} />
      <span className="wrap-anywhere">
        {t("run.brokers_closed", { phase: phaseLabel(t, current.phase) })}
        {current.problem !== null && ` ${t("run.state_unreadable")}`}
        {current.stale && ` ${t("run.state_stale", { time: current.updated_at ? fmtDateTime(locale, current.updated_at) : "–" })}`}
      </span>
    </div>
  );
}

export function AlertBand() {
  const { t } = useI18n();
  const q = useApi<AlertsResp>("/api/alerts");
  const d = q.data;
  if (!d) return null;
  if (!d.available) {
    return (
      <section aria-label={t("alerts.title")} className="rounded-lg bg-surface-2 px-3 py-2.5 text-sm text-ink-2">
        {t("alerts.unavailable")}
      </section>
    );
  }
  const firing = d.alerts.filter((a) => a.state === "firing");
  if (firing.length === 0) {
    return (
      <section aria-label={t("alerts.title")} className="flex items-center gap-2 rounded-lg bg-surface-2 px-3 py-2.5 text-sm">
        <StatusBadge status="good" label={t("alerts.none")} />
      </section>
    );
  }
  return (
    <section aria-label={t("alerts.title")} className="rounded-lg border border-line-strong bg-critical-soft px-3 py-2.5">
      <h2 className="mb-2 text-sm font-semibold text-ink">{t("alerts.active", { count: firing.length })}</h2>
      <ul className="flex flex-col gap-1.5 text-sm text-ink">
        {firing.map((a) => (
          <li key={`${a.name}-${a.subject}`} className="flex flex-wrap items-center gap-2">
            <StatusBadge
              status={a.severity === "critical" ? "critical" : a.severity === "warning" ? "warning" : "neutral"}
              label={alertLabel(t, a.name)}
            />
            {a.subject && <Mono>{a.subject}</Mono>}
          </li>
        ))}
      </ul>
    </section>
  );
}
