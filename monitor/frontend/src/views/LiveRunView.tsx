import { useMemo } from "react";
import { useI18n } from "../i18n";
import { fmtDuration, fmtInt, fmtNum, fmtPct, fmtTime } from "../lib/format";
import { archLabel, phaseLabel, wanLabel } from "../lib/labels";
import { useApi } from "../lib/time";
import { IndicativeNote, RunStateNote, type RunCurrent } from "../components/RunParts";
import { Plot, type PlotBand, type Row } from "../components/RunCharts";
import { EmptyState, ErrorState, Mono, Panel, Skeleton } from "../components/ui";

interface Window {
  t: number; n_results: number | null; n_expected: number | null; p50_ms: number | null; p95_ms: number | null;
  queue_len: number | null; decision_cpu: number | null;
}
interface Live { run_id: string | null; windows: Window[]; outages: { start: number; end: number | null }[] }

function Item({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="rounded-lg bg-surface-2 p-3">
      <dt className="text-sm text-ink-2">{label}</dt>
      <dd className="num mt-1 font-semibold text-ink wrap-anywhere">{value}</dd>
    </div>
  );
}

export function LiveRunView() {
  const { t, locale } = useI18n();
  const current = useApi<RunCurrent>("/api/run/current");
  const live = useApi<Live>("/api/run/live");
  const c = current.data;
  const windows = useMemo(() => live.data?.windows ?? [], [live.data]);

  const rows: Row[] = useMemo(() => windows.map((w) => ({
    ...w,
    missing: w.n_expected !== null && w.n_results !== null ? w.n_expected - w.n_results : null,
  })), [windows]);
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
  const xFormat = (v: number) => fmtTime(locale, v);

  if (current.error) return <ErrorState error={current.error} onRetry={current.reload} />;
  if (!c) return <Skeleton lines={6} />;

  const chart = (key: string, title: string, series: { key: string; label: string; color: string; dash?: string }[], kind: "line" | "bar", yFormat: (v: number) => string) => (
    <Panel key={key} title={title} meta={<IndicativeNote />}>
      <Plot
        kind={kind}
        data={rows}
        xKey="t"
        xNumeric
        domain={span}
        series={series}
        bands={bands}
        xFormat={xFormat}
        yFormat={yFormat}
        ariaLabel={title}
      />
    </Panel>
  );
  const ms = (v: number) => t("units.ms", { value: fmtNum(locale, v, 0) });
  const count = (v: number) => fmtInt(locale, v);

  return (
    <div className="space-y-5">
      <RunStateNote current={c} />
      <Panel title={t("run.title")} meta={<IndicativeNote />}>
        {!c.active ? (
          <EmptyState title={t("run.idle")} hint={t("run.idle_hint")} />
        ) : (
          <dl className="grid grid-cols-1 gap-3 min-[420px]:grid-cols-2 lg:grid-cols-4">
            <Item label={t("run.run_id")} value={c.run_id ? <Mono>{c.run_id}</Mono> : "–"} />
            <Item label={t("run.phase")} value={phaseLabel(t, c.phase)} />
            <Item label={t("run.remaining")} value={fmtDuration(t, locale, c.phase_remaining_s)} />
            <Item label={t("run.round")} value={c.round === null ? "–" : fmtInt(locale, c.round)} />
            <Item label={t("field.arch")} value={c.condition.arch ? archLabel(t, c.condition.arch) : "–"} />
            <Item label={t("run.profile")} value={c.condition.profile ? <Mono>{c.condition.profile}</Mono> : "–"} />
            <Item label={t("run.devices")} value={c.condition.devices === null ? "–" : fmtInt(locale, c.condition.devices)} />
            <Item label={t("run.outage_s")} value={c.condition.outage_s ? fmtDuration(t, locale, c.condition.outage_s) : t("run.no_outage")} />
            <Item label={t("run.store_forward")} value={c.condition.store_forward === null ? "–" : c.condition.store_forward ? t("run.on") : t("run.off")} />
            <Item label={t("run.wan")} value={c.wan_state ? wanLabel(t, c.wan_state) : "–"} />
            <Item label={t("run.progress")} value={c.done === null || c.total === null ? "–" : `${fmtInt(locale, c.done)} / ${fmtInt(locale, c.total)}`} />
            <Item label={t("run.eta")} value={fmtDuration(t, locale, c.eta_s)} />
          </dl>
        )}
      </Panel>
      {live.error ? (
        <ErrorState error={live.error} onRetry={live.reload} />
      ) : rows.length === 0 ? (
        <Panel title={t("run.windows_title")}><EmptyState title={t("run.no_windows")} /></Panel>
      ) : (
        <div className="grid gap-5 xl:grid-cols-2">
          {chart("latency", t("run.latency_title"), [
            { key: "p50_ms", label: t("run.p50"), color: "var(--s1)" },
            { key: "p95_ms", label: t("run.p95"), color: "var(--s2)", dash: "6 4" },
          ], "line", ms)}
          {chart("decisions", t("run.decisions_title"), [{ key: "n_results", label: t("run.decisions"), color: "var(--s3)" }], "bar", count)}
          {chart("missing", t("run.missing_title"), [{ key: "missing", label: t("run.missing"), color: "var(--s4)" }], "bar", count)}
          {chart("queue", t("run.queue_title"), [{ key: "queue_len", label: t("run.queue"), color: "var(--s5)" }], "line", count)}
          {chart("cpu", t("run.cpu_title"), [{ key: "decision_cpu", label: t("run.cpu"), color: "var(--s6)" }], "line", (v) => fmtPct(locale, v, 0))}
        </div>
      )}
    </div>
  );
}
