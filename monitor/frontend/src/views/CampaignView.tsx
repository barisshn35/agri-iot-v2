import { Fragment, useState } from "react";
import { useI18n } from "../i18n";
import { buildUrl } from "../lib/api";
import { fmtDateTime, fmtDuration, fmtFixed, fmtInt } from "../lib/format";
import { archLabel, phaseLabel, runReasonLabel, runStatusLabel } from "../lib/labels";
import { hashParam } from "../lib/hashparams";
import { useApi } from "../lib/time";
import { CheckList, StepTimeline, type Check, type Step } from "../components/RunProgress";
import { Button, EmptyState, ErrorState, Mono, Panel, SelectField, Skeleton, StatusBadge, SCROLL_FOCUS, scrollable } from "../components/ui";

interface RunRow {
  run_id: string; family: string | null; round: number | null; arch: string | null; profile: string | null;
  devices: number | null; outage_s: number | null; store_forward: boolean | null; status: string; reason: string | null;
  clock_offset_ms: number | null; profile_check: boolean | null; store_forward_check: boolean | null; duration_s: number | null;
  failed_step: string | null; finished_at: number | null;
}
interface RunDetail { run_id: string; status: string; target: string; steps: Step[]; checks: Check[] }
const SINCE: [string, string][] = [
  ["24h", "campaign.since_24h"], ["7d", "campaign.since_7d"], ["30d", "campaign.since_30d"], ["90d", "campaign.since_90d"],
  ["365d", "campaign.since_365d"], ["all", "campaign.since_all"],
];
interface Campaign {
  matrix: string | null;
  matrices: string[];
  progress: { family: string; round: number | null; total: number; ended: number; ok: number }[];
  runs: RunRow[];
  page: number;
  pages: number;
  filtered: number;
  options: { status: string[]; family: string[]; arch: string[]; profile: string[] };
  total_runs: number;
  eta_s: number | null;
  ends_at: number | null;
}

const statusTone = (status: string) => (status === "ok" ? "good" : status === "running" ? "neutral" : status === "incomplete" ? "warning" : "critical");

export function CampaignView() {
  const { t, locale, lang } = useI18n();
  const [matrix, setMatrixState] = useState(() => hashParam("matrix") ?? "");
  const [since, setSinceState] = useState<string>("all");
  const [pageNumber, setPage] = useState(1);
  const [open, setOpen] = useState<string | null>(() => hashParam("run"));
  const setMatrix = (value: string) => { setMatrixState(value); setPage(1); };
  const setSince = (value: string) => { setSinceState(value); setPage(1); };
  const [status, setStatus] = useState("");
  const [family, setFamily] = useState("");
  const [arch, setArch] = useState("");
  const [profile, setProfile] = useState("");
  const query = { matrix: matrix || undefined, status: status || undefined, family: family || undefined, arch: arch || undefined, profile: profile || undefined,
    since: since === "all" ? undefined : since };
  const q = useApi<Campaign>("/api/campaign", { ...query, page: pageNumber });
  const d = q.data;
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (!d) return <Skeleton lines={8} />;
  if (!d.matrix) {
    return <Panel title={t("campaign.title")}><EmptyState title={t("campaign.empty")} hint={t("campaign.empty_hint")} /></Panel>;
  }
  const all = t("campaign.all");
  const check = (value: boolean | null) => (value === null
    ? <span className="text-muted">—</span>
    : <StatusBadge status={value ? "good" : "critical"} label={value ? t("campaign.passed") : t("campaign.not_passed")} />);

  return (
    <div className="space-y-5">
      <Panel
        title={t("campaign.progress_title")}
        meta={d.ends_at ? t("campaign.eta", { time: fmtDateTime(locale, d.ends_at, false), left: fmtDuration(t, locale, d.eta_s) }) : t("campaign.no_eta")}
        actions={
          <SelectField<string>
            label={t("campaign.matrix")}
            icon="flask"
            value={d.matrix}
            onChange={setMatrix}
            options={d.matrices.map((m) => ({ value: m, label: m }))}
          />
        }
      >
        {d.progress.length === 0 ? (
          <EmptyState title={t("campaign.no_runs")} />
        ) : (
          <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
            <table className="w-full min-w-[480px] text-sm">
              <caption className="sr-only">{t("campaign.progress_title")}</caption>
              <thead>
                <tr className="border-b border-line text-left text-ink-2">
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.family")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("campaign.round")}</th>
                  <th scope="col" className="w-1/3 py-2 pr-3 font-semibold">{t("campaign.progress")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("campaign.ended")}</th>
                  <th scope="col" className="py-2 text-right font-semibold">{t("campaign.valid_count")}</th>
                </tr>
              </thead>
              <tbody>
                {d.progress.map((p) => (
                  <tr key={`${p.family}-${p.round}`} className="border-b border-line last:border-0">
                    <th scope="row" className="py-2 pr-3 text-left font-semibold"><Mono>{p.family}</Mono></th>
                    <td className="num py-2 pr-3 text-right">{p.round === null ? "—" : fmtInt(locale, p.round)}</td>
                    <td className="py-2 pr-3">
                      <div className="h-2 w-full rounded-full bg-surface-3" role="img" aria-label={t("campaign.progress_aria", { ended: p.ended, total: p.total })}>
                        <div className="h-2 rounded-full bg-accent" style={{ width: `${p.total ? Math.min(100, (p.ended / p.total) * 100) : 0}%` }} />
                      </div>
                    </td>
                    <td className="num py-2 pr-3 text-right">{`${fmtInt(locale, p.ended)} / ${fmtInt(locale, p.total)}`}</td>
                    <td className="num py-2 text-right">{fmtInt(locale, p.ok)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel
        title={t("campaign.runs_title")}
        meta={t("campaign.runs_meta", { shown: fmtInt(locale, d.filtered), total: fmtInt(locale, d.total_runs) })}
        actions={<Button href={buildUrl("/api/campaign/runs.csv", { ...query, matrix: d.matrix, lang })} icon="download" download>{t("export.label")}</Button>}
      >
        <div className="mb-4 flex flex-wrap gap-x-4 gap-y-2">
          <SelectField<string>
            label={t("campaign.since")}
            value={since}
            onChange={setSince}
            options={SINCE.map(([value, key]) => ({ value, label: t(key) }))}
          />
          <SelectField<string>
            label={t("campaign.status")}
            value={status}
            onChange={setStatus}
            options={[{ value: "", label: all }, ...d.options.status.map((s) => ({ value: s, label: runStatusLabel(t, s) }))]}
          />
          <SelectField<string>
            label={t("campaign.family")}
            value={family}
            onChange={setFamily}
            options={[{ value: "", label: all }, ...d.options.family.map((s) => ({ value: s, label: s }))]}
          />
          <SelectField<string>
            label={t("field.arch")}
            value={arch}
            onChange={setArch}
            options={[{ value: "", label: all }, ...d.options.arch.map((s) => ({ value: s, label: archLabel(t, s) }))]}
          />
          <SelectField<string>
            label={t("run.profile")}
            value={profile}
            onChange={setProfile}
            options={[{ value: "", label: all }, ...d.options.profile.map((s) => ({ value: s, label: s }))]}
          />
        </div>
        {d.runs.length === 0 ? (
          <EmptyState title={t("campaign.no_runs")} />
        ) : (
          <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
            <table className="w-full min-w-[920px] text-sm">
              <caption className="sr-only">{t("campaign.runs_title")}</caption>
              <thead>
                <tr className="border-b border-line text-left text-ink-2">
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("run.run_id")}</th>
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.status")}</th>
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.failed_step")}</th>
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.reason")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("campaign.clock_offset")}</th>
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.profile_check")}</th>
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("campaign.sf_check")}</th>
                  <th scope="col" className="py-2 text-right font-semibold">{t("campaign.duration")}</th>
                </tr>
              </thead>
              <tbody>
                {d.runs.map((r) => (
                  <Fragment key={r.run_id}>
                  <tr className="border-b border-line align-top last:border-0">
                    <th scope="row" className="py-2 pr-3 text-left font-semibold">
                      <button type="button" aria-expanded={open === r.run_id} onClick={() => setOpen(open === r.run_id ? null : r.run_id)}
                        className="text-left text-ink underline decoration-line-strong underline-offset-2">
                        <Mono>{r.run_id}</Mono>
                      </button>
                    </th>
                    <td className="py-2 pr-3"><StatusBadge status={statusTone(r.status)} label={runStatusLabel(t, r.status)} /></td>
                    <td className="py-2 pr-3">{r.failed_step ? phaseLabel(t, r.failed_step) : "—"}</td>
                    <td className="max-w-[320px] py-2 pr-3 text-ink-2 wrap-anywhere" title={r.reason ?? undefined}>{runReasonLabel(t, r.reason)}</td>
                    <td className="num py-2 pr-3 text-right">{r.clock_offset_ms === null ? "—" : t("units.ms", { value: fmtFixed(locale, r.clock_offset_ms, 2) })}</td>
                    <td className="py-2 pr-3">{check(r.profile_check)}</td>
                    <td className="py-2 pr-3">{check(r.store_forward_check)}</td>
                    <td className="num py-2 text-right">{fmtDuration(t, locale, r.duration_s)}</td>
                  </tr>
                  {open === r.run_id && d.matrix && (
                    <tr className="border-b border-line">
                      <td colSpan={8} className="bg-surface-2 p-3"><RunDetailView matrix={d.matrix} runId={r.run_id} /></td>
                    </tr>
                  )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {d.pages > 1 && (
          <nav aria-label={t("campaign.pages")} className="mt-3 flex items-center justify-end gap-2 text-sm">
            <Button onClick={() => setPage(Math.max(1, d.page - 1))} disabled={d.page <= 1}>{t("campaign.prev")}</Button>
            <span className="num text-ink-2">{t("campaign.page_of", { page: fmtInt(locale, d.page), pages: fmtInt(locale, d.pages) })}</span>
            <Button onClick={() => setPage(Math.min(d.pages, d.page + 1))} disabled={d.page >= d.pages}>{t("campaign.next")}</Button>
          </nav>
        )}
      </Panel>
    </div>
  );
}

function RunDetailView({ matrix, runId }: { matrix: string; runId: string }) {
  const { t } = useI18n();
  const q = useApi<RunDetail>("/api/campaign/run", { matrix, run_id: runId });
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (!q.data) return <Skeleton lines={4} />;
  return (
    <div className="space-y-4">
      <StepTimeline steps={q.data.steps} title={t("steps.title")} />
      <section aria-label={t("checks.title")}>
        <h4 className="mb-2 text-sm font-semibold text-ink">{t("checks.title")}</h4>
        <CheckList checks={q.data.checks} />
      </section>
    </div>
  );
}
