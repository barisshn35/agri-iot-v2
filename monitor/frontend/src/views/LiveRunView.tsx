import { useMemo } from "react";
import { useI18n } from "../i18n";
import { DASH, show } from "../lib/fieldfmt";
import { fmtDuration, fmtInt, fmtNum, fmtPct, fmtTime } from "../lib/format";
import { phaseLabel, wanLabel } from "../lib/labels";
import { latest, messageRate, missing, type LiveWindow } from "../lib/runstats";
import { useApi } from "../lib/time";
import { PhaseCalendar } from "../components/PhaseCalendar";
import { IndicativeBadge, RunStateNote, type RunCurrent } from "../components/RunParts";
import { Plot, type PlotBand, type Row } from "../components/RunCharts";
import { EmptyState, ErrorState, Mono, Panel, Skeleton } from "../components/ui";
import { CheckList, EtaFacts, ProgressBands, RecentRuns, StepTimeline } from "../components/RunProgress";

interface Live {
  run_id: string | null;
  matrix: string | null;
  windows: LiveWindow[];
  outages: { start: number; end: number | null }[];
  anomalies: { available: boolean; window_s: number; detected: number | null; injected: number | null; coverage: number | null };
  ts: number;
}

const PLACEMENT_LINE: Record<string, string> = { edge: "bg-l-field", fog: "bg-l-wan-a", cloud: "bg-l-wan-b" };

function Kpi({ label, value, note, tone = "neutral" }: { label: string; value: string; note?: string; tone?: "neutral" | "warning" | "critical" }) {
  const color = value === DASH ? "text-muted" : tone === "critical" ? "text-critical" : tone === "warning" ? "text-warning" : "text-ink";
  return (
    <div className="min-w-0 px-4 py-3">
      <dt className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{label}</dt>
      <dd className={`num mt-1 text-3xl font-extrabold leading-tight ${color}`}>{value}</dd>
      {note && <dd className="mt-0.5 text-xs text-muted">{note}</dd>}
    </div>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{label}</dt>
      <dd className="mt-0.5 font-semibold text-ink wrap-anywhere">{children}</dd>
    </div>
  );
}

export function LiveRunView() {
  const { t, locale } = useI18n();
  const current = useApi<RunCurrent>("/api/run/current");
  const live = useApi<Live>("/api/run/live");
  const c = current.data;
  const windows = useMemo(() => live.data?.windows ?? [], [live.data]);
  const rows: Row[] = useMemo(() => windows.map((w) => ({ ...w, missing: missing(w) })), [windows]);
  const span = useMemo<[number, number] | undefined>(
    () => (windows.length ? [windows[0].t, windows[windows.length - 1].t] : undefined),
    [windows],
  );
  const bands: PlotBand[] = useMemo(() => {
    if (!span) return [];
    return (live.data?.outages ?? [])
      .filter((o) => (o.end ?? span[1]) >= span[0] && o.start <= span[1])
      .map((o) => ({ from: Math.max(o.start, span[0]), to: Math.min(o.end ?? span[1], span[1]), label: t("run.outage_band") }));
  }, [live.data, span, t]);

  if (current.error) return <ErrorState error={current.error} onRetry={current.reload} />;
  if (!c) return <Skeleton lines={6} />;

  const ms = (v: number) => t("units.ms", { value: fmtNum(locale, v, 0) });
  const count = (v: number) => fmtInt(locale, v);
  const rate = messageRate(windows);
  const p50 = latest(windows, "p50_ms");
  const p95 = latest(windows, "p95_ms");
  const queue = latest(windows, "queue_len");
  const lastMissing = windows.length ? missing(windows[windows.length - 1]) : null;
  const anomalies = live.data?.anomalies;
  const outageCount = live.data?.outages.length ?? 0;
  const placement = c.condition.arch ?? c.placement;
  const now = live.data?.ts ?? c.ts ?? c.updated_at ?? 0;

  const chart = (key: string, title: string, series: { key: string; label: string; color: string; dash?: string }[], kind: "line" | "bar", yFormat: (v: number) => string) => (
    <section key={key} aria-label={title} className="rounded-xl border border-line bg-surface p-4">
      <h3 className="mb-3 font-semibold text-ink">{title}</h3>
      <Plot kind={kind} data={rows} xKey="t" xNumeric domain={span} series={series} bands={bands}
        xFormat={(v: number) => fmtTime(locale, v)} yFormat={yFormat} ariaLabel={title} />
    </section>
  );

  return (
    <div className="space-y-4">
      <IndicativeBadge hint />
      <RunStateNote current={c} />
      <ProgressBands current={c} now={now} />
      {!c.active ? (
        <div className="rounded-xl border border-line bg-surface p-4"><EmptyState title={t("run.idle")} hint={t("run.idle_hint")} /></div>
      ) : (
        <>
          <section aria-labelledby="run-id" className="grid gap-4 rounded-xl border border-line bg-surface p-4 lg:grid-cols-[minmax(0,1fr)_auto]">
            <div className="min-w-0">
              <p className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{t("run.run_id")}</p>
              <h2 id="run-id" className="font-mono text-2xl font-semibold text-ink wrap-anywhere">{c.run_id ?? DASH}</h2>
              <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-3 xl:grid-cols-6">
                <Fact label={t("run.matrix")}>{live.data?.matrix ? <Mono>{live.data.matrix}</Mono> : DASH}</Fact>
                <Fact label={t("overview.placement")}>
                  {placement ? (
                    <span className="flex items-center gap-2">
                      <span aria-hidden="true" className={`swatch inline-block h-2 w-6 rounded-full ${PLACEMENT_LINE[placement] ?? "bg-ink"}`} />
                      {placement}
                    </span>
                  ) : DASH}
                </Fact>
                <Fact label={t("run.profile")}>{c.condition.profile ?? c.profile ?? DASH}</Fact>
                <Fact label={t("run.devices")}>{show(c.condition.devices, (v) => fmtInt(locale, v))}</Fact>
                <Fact label={t("run.store_forward")}>{c.condition.store_forward === null ? DASH : c.condition.store_forward ? t("run.on") : t("run.off")}</Fact>
                <Fact label={t("run.wan")}>{c.wan_state ? wanLabel(t, c.wan_state) : DASH}</Fact>
              </dl>
            </div>
            <div className="flex items-end gap-6 lg:flex-col lg:items-end lg:justify-between">
              <div className="lg:text-right">
                <p className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{t("run.progress")}</p>
                <p className="num text-3xl font-extrabold text-ink">
                  {c.done === null || c.total === null ? DASH : `${fmtInt(locale, c.done)} / ${fmtInt(locale, c.total)}`}
                </p>
              </div>
              {c.eta_s !== null && <p className="text-sm text-ink-2 lg:text-right">{t("run.eta_left", { eta: fmtDuration(t, locale, c.eta_s) })}</p>}
            </div>
          </section>
          <PhaseCalendar phase={c.phase} outageS={c.condition.outage_s} startedAt={c.phase_started_at} endsAt={c.phase_ends_at}
            now={live.data?.ts ?? c.updated_at ?? 0} />
          <dl className="grid grid-cols-2 divide-line overflow-hidden rounded-xl border border-line bg-surface sm:grid-cols-3 xl:grid-cols-6 xl:divide-x">
            <Kpi label={t("run.rate")} value={show(rate, (v) => t("run.rate_value", { value: fmtNum(locale, v, 1) }))} />
            <Kpi label={t("run.p50")} value={show(p50, ms)} />
            <Kpi label={t("run.p95")} value={show(p95, ms)} tone={p95 !== null && p95 > 1000 ? "warning" : "neutral"} />
            <Kpi label={t("run.queue")} value={show(queue, count)} tone={queue !== null && queue > 0 ? "warning" : "neutral"} />
            <Kpi label={t("run.anomaly_coverage")}
              value={anomalies?.coverage === null || anomalies?.coverage === undefined ? DASH : fmtPct(locale, anomalies.coverage * 100, 0)}
              note={anomalies?.available ? t("run.anomaly_note", { detected: fmtInt(locale, anomalies.detected ?? 0), injected: fmtInt(locale, anomalies.injected ?? 0) }) : t("run.anomaly_unavailable")} />
            <Kpi label={t("run.missing")} value={show(lastMissing, count)} tone={lastMissing ? "critical" : "neutral"}
              note={t("run.outages_count", { count: outageCount })} />
          </dl>
          <Panel title={t("steps.title")} meta={t("run.phase_now", { phase: phaseLabel(t, c.phase) })}>
            <div className="space-y-5">
              <EtaFacts current={c} now={now} />
              {c.progress?.available && c.progress.steps?.length ? (
                <>
                  <StepTimeline steps={c.progress.steps} title={t("steps.title")} />
                  <section aria-label={t("checks.title")}>
                    <h3 className="mb-2 text-sm font-semibold text-ink">{t("checks.title")}</h3>
                    <CheckList checks={c.progress.checks ?? []} />
                  </section>
                </>
              ) : (
                <EmptyState title={t("steps.unavailable")} hint={t("steps.unavailable_hint")} />
              )}
            </div>
          </Panel>
        </>
      )}
      {live.error ? (
        <ErrorState error={live.error} onRetry={live.reload} />
      ) : rows.length === 0 ? (
        c.active && <div className="rounded-xl border border-line bg-surface p-4"><EmptyState title={t("run.no_windows")} /></div>
      ) : (
        <div className="grid gap-4 xl:grid-cols-2">
          {chart("latency", t("run.latency_title"), [
            { key: "p50_ms", label: t("run.p50"), color: "var(--s1)" },
            { key: "p95_ms", label: t("run.p95"), color: "var(--s2)", dash: "6 4" },
          ], "line", ms)}
          {chart("decisions", t("run.decisions_title"), [{ key: "n_results", label: t("run.decisions"), color: "var(--s3)" }], "bar", count)}
          {chart("queue", t("run.queue_title"), [{ key: "queue_len", label: t("run.queue"), color: "var(--s4)" }], "line", count)}
          {chart("missing", t("run.missing_title"), [{ key: "missing", label: t("run.missing"), color: "var(--s8)" }], "bar", count)}
        </div>
      )}
      <Panel title={t("recent.title")} actions={<a className="text-sm text-ink underline" href="#/campaign">{t("recent.to_campaign")}</a>}>
        <RecentRuns />
      </Panel>
    </div>
  );
}
