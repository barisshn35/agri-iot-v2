import { useI18n, type T } from "../i18n";
import { fmtDateTime, fmtDuration, fmtInt, fmtNum, fmtTime } from "../lib/format";
import { phaseLabel, runReasonLabel, runStatusLabel } from "../lib/labels";
import { useApi } from "../lib/time";
import type { RunCurrent } from "./RunParts";
import { EmptyState, Icon, Mono, StatusBadge, SCROLL_FOCUS, scrollable, type Status } from "./ui";

export type StepStatus = "pending" | "running" | "done" | "warn" | "fail" | "skipped";
export type CheckStatus = "pass" | "warn" | "fail" | "pending";
export interface Step { name: string; status: StepStatus; started_at: number | null; duration_s: number | null; detail: string }
export interface Check { name: string; status: CheckStatus; reason: string }
export interface Eta { phase_end: number | null; run_end: number | null; campaign_end: number | null; remaining_runs: number | null; ratio: number | null }
export interface Progress {
  available: boolean;
  run_id?: string | null;
  updated_at?: number | null;
  stale?: boolean;
  target?: "virtual" | "field";
  steps?: Step[];
  checks?: Check[];
  operator?: { text: string; since: number | null } | null;
  last_error?: { kind: string; message: string; at: number | null } | null;
  eta?: Eta;
  campaign?: { matrix: string | null; done: number | null; total: number | null };
}
export interface RecentRun { matrix: string; run_id: string; status: string; reason: string | null; duration_s: number | null; failed_step: string | null; finished_at: number | null }

const STEP_TONE: Record<StepStatus, Status> = { pending: "neutral", running: "neutral", done: "good", warn: "warning", fail: "critical", skipped: "neutral" };
const CHECK_TONE: Record<CheckStatus, Status> = { pass: "good", warn: "warning", fail: "critical", pending: "neutral" };
const STEP_KEY: Record<StepStatus, string> = {
  pending: "steps.pending", running: "steps.running", done: "steps.done", warn: "steps.warn", fail: "steps.fail", skipped: "steps.skipped",
};
const CHECK_STATUS_KEY: Record<CheckStatus, string> = {
  pass: "checks.status_pass", warn: "checks.status_warn", fail: "checks.status_fail", pending: "checks.status_pending",
};
const CHECK_KEY: Record<string, string> = {
  profile: "checks.profile", infra: "checks.infra", sessions: "checks.sessions", placement: "checks.placement", panel: "checks.panel",
  clock: "checks.clock", store_forward: "checks.store_forward", sync: "checks.sync", anomaly_mode: "checks.anomaly_mode",
  firmware: "checks.firmware", config: "checks.config", wifi_txpower: "checks.wifi_txpower", rssi_band: "checks.rssi_band",
};
const OPERATOR_PROMPTS: [string, string][] = [
  ["Cut the power of N2", "operator.cut_n2"],
  ["Restore the power of N2", "operator.restore_n2"],
  ["Move N1 to the weak Wi-Fi position", "operator.n1_weak"],
  ["The weak block is over", "operator.n1_back"],
  ["Move N1 back to its normal position", "operator.n1_back"],
  ["Reflash both nodes", "operator.reflash"],
  ["Hub battery", "operator.hub_battery"],
];

export function operatorLabel(t: T, text: string): string {
  const hit = OPERATOR_PROMPTS.find(([prefix]) => text.startsWith(prefix));
  return hit ? t(hit[1]) : text;
}

function stepLabel(t: T, name: string): string {
  return phaseLabel(t, name);
}

function clock(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

export function ProgressBands({ current, now }: { current: RunCurrent; now: number }) {
  const { t, locale } = useI18n();
  const p = current.progress;
  const operator = p?.available ? p.operator : null;
  const error = p?.available ? p.last_error : null;
  const crashed = current.active && current.stale;
  if (!operator && !error && !crashed) return null;
  return (
    <div className="space-y-2">
      {operator && (
        <div role="alert" className="flex items-start gap-3 rounded-xl border-2 border-warning bg-warning-soft px-4 py-3">
          <Icon name="alert" size={20} className="mt-0.5 shrink-0 text-warning" />
          <div className="min-w-0">
            <p className="font-semibold text-ink">{t("operator.waiting_title")}</p>
            <p className="text-ink wrap-anywhere">{operatorLabel(t, operator.text)}</p>
            {operator.since !== null && (
              <p className="num text-sm text-ink-2">{t("operator.since", { time: fmtTime(locale, operator.since), wait: clock(now - operator.since) })}</p>
            )}
          </div>
        </div>
      )}
      {(error || crashed) && (
        <div role="alert" className="flex items-start gap-3 rounded-xl border-2 border-critical bg-critical-soft px-4 py-3">
          <Icon name="alert" size={20} className="mt-0.5 shrink-0 text-critical" />
          <div className="min-w-0">
            <p className="font-semibold text-ink">{crashed ? t("operator.stale_title") : error?.kind === "interrupted" ? t("operator.stopped_title") : t("operator.error_title")}</p>
            {crashed && <p className="text-ink">{t("operator.stale_hint", { time: current.updated_at ? fmtDateTime(locale, current.updated_at) : "—" })}</p>}
            {error && (
              <p className="text-ink wrap-anywhere">
                {error.message}
                {error.at !== null && <span className="num text-ink-2">{` (${fmtDateTime(locale, error.at)})`}</span>}
              </p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function StepTimeline({ steps, title }: { steps: Step[]; title: string }) {
  const { t, locale } = useI18n();
  if (!steps.length) return <EmptyState title={t("steps.none")} />;
  return (
    <ol aria-label={title} className="grid gap-1.5">
      {steps.map((s) => (
        <li key={s.name} aria-current={s.status === "running" ? "step" : undefined}
          className={`grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-3 gap-y-0.5 rounded-md px-3 py-2 sm:grid-cols-[minmax(0,12rem)_8rem_6rem_6rem_minmax(0,1fr)] ${
            s.status === "running" ? "bg-surface-2 ring-1 ring-line-strong" : s.status === "pending" || s.status === "skipped" ? "text-ink-2" : ""}`}>
          <span className={`min-w-0 text-sm ${s.status === "running" ? "font-semibold text-ink" : ""}`}>{stepLabel(t, s.name)}</span>
          <span className="justify-self-end sm:justify-self-start">
            <StatusBadge status={STEP_TONE[s.status]} label={t(STEP_KEY[s.status])} icon={s.status === "running" ? "clock" : s.status === "skipped" || s.status === "pending" ? "more" : undefined} />
          </span>
          <span className="num text-sm text-ink-2">{s.started_at !== null ? fmtTime(locale, s.started_at) : "—"}</span>
          <span className="num text-sm text-ink-2">{s.duration_s !== null ? fmtDuration(t, locale, s.duration_s) : "—"}</span>
          <span className="col-span-2 min-w-0 text-sm text-critical wrap-anywhere sm:col-span-1">{s.detail ? runReasonLabel(t, s.detail) : ""}</span>
        </li>
      ))}
    </ol>
  );
}

export function CheckList({ checks }: { checks: Check[] }) {
  const { t } = useI18n();
  if (!checks.length) return null;
  return (
    <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
      {checks.map((c) => (
        <li key={c.name} className="flex min-w-0 flex-col gap-1 rounded-md border border-line px-3 py-2">
          <span className="flex items-center justify-between gap-2">
            <span className="text-sm font-semibold text-ink">{CHECK_KEY[c.name] ? t(CHECK_KEY[c.name]) : c.name}</span>
            <StatusBadge status={CHECK_TONE[c.status]} label={t(CHECK_STATUS_KEY[c.status])} icon={c.status === "pending" ? "more" : undefined} />
          </span>
          {c.reason && <span className="text-xs text-ink-2 wrap-anywhere">{c.reason}</span>}
        </li>
      ))}
    </ul>
  );
}

function Fact({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{label}</dt>
      <dd className="num mt-0.5 text-2xl font-extrabold text-ink">{value}</dd>
      {note && <dd className="text-xs text-ink-2">{note}</dd>}
    </div>
  );
}

export function EtaFacts({ current, now }: { current: RunCurrent; now: number }) {
  const { t, locale } = useI18n();
  const eta = current.progress?.available ? current.progress.eta : undefined;
  const phaseEnd = current.phase_ends_at;
  const runEnd = eta?.run_end ?? null;
  const campaignEnd = eta?.campaign_end ?? (current.eta_s !== null ? now + current.eta_s : null);
  const remainingRuns = eta?.remaining_runs ?? (current.total !== null && current.done !== null ? Math.max(0, current.total - current.done - 1) : null);
  return (
    <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
      <Fact label={t("eta.phase")} value={phaseEnd !== null ? clock(phaseEnd - now) : "—"} note={phaseEnd !== null ? fmtTime(locale, phaseEnd, false) : undefined} />
      <Fact label={t("eta.run")} value={runEnd !== null ? clock(runEnd - now) : "—"} note={runEnd !== null ? fmtTime(locale, runEnd, false) : undefined} />
      <Fact label={t("eta.campaign")} value={campaignEnd !== null ? fmtTime(locale, campaignEnd, false) : "—"} note={campaignEnd !== null ? fmtDateTime(locale, campaignEnd, false) : undefined} />
      <Fact label={t("eta.remaining_runs")} value={remainingRuns !== null ? fmtInt(locale, remainingRuns) : "—"}
        note={eta?.ratio ? t("eta.ratio", { ratio: fmtNum(locale, eta.ratio, 2) }) : undefined} />
    </dl>
  );
}

export function RecentRuns() {
  const { t, locale } = useI18n();
  const q = useApi<{ runs: RecentRun[] }>("/api/run/recent");
  const runs = q.data?.runs ?? [];
  if (!runs.length) return <EmptyState title={t("recent.none")} />;
  return (
    <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
      <table className="w-full min-w-[560px] text-sm">
        <caption className="sr-only">{t("recent.title")}</caption>
        <thead>
          <tr className="border-b border-line-strong text-left text-ink-2">
            <th scope="col" className="py-2 pr-3 font-semibold">{t("run.run_id")}</th>
            <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.status")}</th>
            <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.reason")}</th>
            <th scope="col" className="py-2 text-right font-semibold">{t("campaign.duration")}</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={`${r.matrix}/${r.run_id}`} className="border-b border-line align-top last:border-0">
              <th scope="row" className="py-2 pr-3 text-left font-normal">
                <a className="text-ink underline" href={`#/campaign?matrix=${encodeURIComponent(r.matrix)}&run=${encodeURIComponent(r.run_id)}`}><Mono>{r.run_id}</Mono></a>
              </th>
              <td className="py-2 pr-3"><StatusBadge status={r.status === "ok" ? "good" : r.status === "incomplete" ? "warning" : "critical"} label={runStatusLabel(t, r.status)} /></td>
              <td className="py-2 pr-3 text-ink-2 wrap-anywhere" title={r.reason ?? undefined}>
                {r.failed_step ? `${stepLabel(t, r.failed_step)}: ` : ""}{runReasonLabel(t, r.reason)}
              </td>
              <td className="num py-2 text-right">{fmtDuration(t, locale, r.duration_s)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
