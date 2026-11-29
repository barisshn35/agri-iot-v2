import { useEffect, useState } from "react";
import { useI18n, type Lang } from "../i18n";
import { buildUrl } from "../lib/api";
import { fmtNum } from "../lib/format";
import { seriesVar } from "../lib/theme";
import { useApi } from "../lib/time";
import { MarkerLegend, Plot, type PlotMarker, type PlotSeries, type Row } from "../components/RunCharts";
import { Legend, swatches } from "../components/ChartParts";
import { Button, EmptyState, ErrorState, Mono, Panel, Segmented, SelectField, Skeleton, SCROLL_FOCUS, scrollable, Sep } from "../components/ui";

type Text = { en: string; tr: string };
type Rq = "rq1_performance" | "rq2_resilience" | "rq3_cost_security";
const RQS: Rq[] = ["rq1_performance", "rq2_resilience", "rq3_cost_security"];
const RQ_KEY: Record<Rq, string> = { rq1_performance: "compare.rq1", rq2_resilience: "compare.rq2", rq3_cost_security: "compare.rq3" };

interface Point { x: number | string; y: number | null; low?: number | null; high?: number | null }
interface Axis { label: Text; unit?: string; scale?: "linear" | "log" | "category" }
interface Chart {
  id: string;
  kind: "bar" | "line" | "table";
  title: Text;
  note?: Text;
  source_csv: string;
  estimated?: boolean;
  x_axis?: Axis;
  y_axis?: Axis;
  series?: { id: string; label: Text; points: Point[] }[];
  markers?: { axis: "x" | "y"; value: number | string; series?: string; limit?: string; label: Text }[];
  shaded?: { from: number | string; to: number | string; label: Text }[];
  columns?: { key: string; label: Text }[];
  rows?: Record<string, string | number | boolean | null>[];
  has_data: boolean;
  source_available: boolean;
}
interface Result {
  output: string;
  rq: Rq;
  status: "ok" | "no_summary" | "invalid";
  reason: string | null;
  charts: Chart[];
  missing: string[];
  manifest: { file: string; fields: { key: string; value?: string | number | boolean | null; count?: number }[] } | null;
}

function toRows(chart: Chart): { rows: Row[]; numeric: boolean } {
  const rows = new Map<number | string, Row>();
  let numeric = true;
  for (const series of chart.series ?? []) {
    for (const point of series.points) {
      if (typeof point.x !== "number") numeric = false;
      const row = rows.get(point.x) ?? { x: point.x };
      row[series.id] = point.y;
      if (typeof point.low === "number" && typeof point.high === "number" && point.y !== null) {
        row[`${series.id}__err`] = [point.y - point.low, point.high - point.y];
      }
      rows.set(point.x, row);
    }
  }
  const list = Array.from(rows.values());
  if (numeric) list.sort((a, b) => Number(a.x) - Number(b.x));
  return { rows: list, numeric: numeric && chart.x_axis?.scale !== "category" };
}

function ChartBlock({ chart, output, rq, lang }: { chart: Chart; output: string; rq: Rq; lang: Lang }) {
  const { t, locale } = useI18n();
  const title = chart.estimated ? t("compare.estimated_title", { title: chart.title[lang] }) : chart.title[lang];
  const unit = chart.y_axis?.unit ? ` ${chart.y_axis.unit}` : "";
  const source = (
    <div className="mt-3 flex flex-wrap items-center gap-2 text-sm text-ink-2">
      <span>{t("compare.source")}</span>
      <Mono>{chart.source_csv}</Mono>
      {chart.source_available ? (
        <Button href={buildUrl("/api/comparison/csv", { output, rq, name: chart.source_csv })} icon="download" download>{t("compare.download_csv")}</Button>
      ) : (
        <span className="text-muted">{t("compare.source_missing")}</span>
      )}
    </div>
  );

  let body;
  if (!chart.has_data) {
    body = <EmptyState title={t("compare.no_chart_data")} />;
  } else if (chart.kind === "table") {
    body = (
      <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
        <table className="w-full min-w-[480px] text-sm">
          <caption className="sr-only">{title}</caption>
          <thead>
            <tr className="border-b border-line text-left text-ink-2">
              {(chart.columns ?? []).map((c) => <th key={c.key} scope="col" className="py-2 pr-3 font-semibold">{c.label[lang]}</th>)}
            </tr>
          </thead>
          <tbody>
            {(chart.rows ?? []).map((row, i) => (
              <tr key={i} className="border-b border-line last:border-0">
                {(chart.columns ?? []).map((c) => {
                  const value = row[c.key];
                  return <td key={c.key} className="num py-2 pr-3">{typeof value === "number" ? fmtNum(locale, value, 4) : value === null || value === undefined ? "—" : String(value)}</td>;
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  } else {
    const { rows, numeric } = toRows(chart);
    const series: PlotSeries[] = (chart.series ?? []).map((s, i) => ({ key: s.id, label: s.label[lang], color: `var(${seriesVar(i)})` }));
    const keysWithError = new Set((chart.series ?? []).filter((s) => s.points.some((p) => typeof p.low === "number")).map((s) => s.id));
    const colorVars = new Map((chart.series ?? []).map((s, i) => [s.id, seriesVar(i)]));
    const markers: PlotMarker[] = (chart.markers ?? []).map((m) => ({
      axis: m.axis,
      value: m.value,
      label: m.label[lang],
      secondary: m.limit !== undefined && m.limit !== "primary",
      colorVar: m.series ? colorVars.get(m.series) : undefined,
    }));
    body = (
      <>
        <p className="mb-2 text-sm text-ink-2">{chart.y_axis?.label[lang] ?? ""}<Sep />{chart.x_axis?.label[lang] ?? ""}</p>
        <Plot
          kind={chart.kind}
          data={rows}
          xKey="x"
          xNumeric={numeric}
          xLog={chart.x_axis?.scale === "log"}
          yLog={chart.y_axis?.scale === "log"}
          series={series}
          errorKey={(s) => (keysWithError.has(s.key) ? `${s.key}__err` : undefined)}
          markers={markers}
          bands={(chart.shaded ?? []).map((b) => ({ from: b.from, to: b.to, label: b.label[lang] }))}
          yFormat={(v) => `${fmtNum(locale, v, 2)}${unit}`}
          height={280}
          ariaLabel={title}
        />
        <Legend label={t("chart.legend")} items={series.map((s) => ({ key: s.key, label: s.label, swatch: swatches.lane(s.color.slice(4, -1)) }))} />
        <MarkerLegend markers={markers} />
      </>
    );
  }
  return (
    <Panel title={title} meta={chart.note?.[lang]}>
      {body}
      {source}
    </Panel>
  );
}

export function ComparisonView() {
  const { t, lang } = useI18n();
  const outputs = useApi<{ outputs: string[] }>("/api/comparison/outputs");
  const names = outputs.data?.outputs;
  const [output, setOutput] = useState("");
  const [rq, setRq] = useState<Rq>("rq1_performance");
  useEffect(() => {
    if (names?.length && !names.includes(output)) setOutput(names[names.length - 1]);
  }, [names, output]);
  const q = useApi<Result>(output ? "/api/comparison" : "", { output, rq });

  if (outputs.error) return <ErrorState error={outputs.error} onRetry={outputs.reload} />;
  if (!names) return <Skeleton lines={6} />;
  if (names.length === 0) {
    return <Panel title={t("compare.title")}><EmptyState title={t("compare.no_output")} hint={t("compare.no_output_hint")} /></Panel>;
  }
  const d = q.data;

  return (
    <div className="space-y-5">
      <Panel
        title={t("compare.title")}
        meta={t("compare.meta")}
        actions={<SelectField<string> label={t("compare.output")} icon="flask" value={output} onChange={setOutput} options={names.map((n) => ({ value: n, label: n }))} />}
      >
        <Segmented<Rq> label={t("compare.rq")} hideLabel value={rq} onChange={setRq} options={RQS.map((r) => ({ value: r, label: t(RQ_KEY[r]) }))} />
        {d?.manifest ? (
          <div className="mt-4 border-t border-line pt-3">
            <h3 className="mb-2 text-ink">{t("compare.manifest", { file: d.manifest.file })}</h3>
            <dl className="grid grid-cols-1 gap-x-4 gap-y-1 text-sm sm:grid-cols-2 lg:grid-cols-3">
              {d.manifest.fields.map((f) => (
                <div key={f.key} className="flex min-w-0 gap-2">
                  <dt className="text-ink-2"><Mono>{f.key}</Mono></dt>
                  <dd className="min-w-0 text-ink wrap-anywhere">{f.count !== undefined ? t("compare.items", { count: f.count }) : String(f.value)}</dd>
                </div>
              ))}
            </dl>
          </div>
        ) : d ? (
          <p className="mt-4 border-t border-line pt-3 text-sm text-ink-2">{t("compare.no_manifest")}</p>
        ) : null}
      </Panel>
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !d ? (
        <Skeleton lines={6} />
      ) : d.status === "no_summary" ? (
        <Panel title={t(RQ_KEY[rq])}><EmptyState title={t("compare.no_summary")} hint={t("compare.no_output_hint")} /></Panel>
      ) : d.status === "invalid" ? (
        <Panel title={t(RQ_KEY[rq])}><EmptyState title={t("compare.invalid")} hint={d.reason ?? undefined} /></Panel>
      ) : (
        <>
          {d.missing.length > 0 && (
            <p role="status" className="rounded-lg bg-surface-2 px-3 py-2.5 text-sm text-ink-2 wrap-anywhere">{t("compare.missing", { ids: d.missing.join(", ") })}</p>
          )}
          {d.charts.map((chart) => <ChartBlock key={chart.id} chart={chart} output={d.output} rq={d.rq} lang={lang} />)}
        </>
      )}
    </div>
  );
}
