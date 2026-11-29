import { useCallback, useMemo, useState } from "react";
import { useI18n } from "../i18n";
import { buildUrl } from "../lib/api";
import { fmtDateTime, fmtDuration, fmtNum, fmtPct } from "../lib/format";
import { archLabel, nodeEventLabel, rangeLabel } from "../lib/labels";
import { prefs } from "../lib/prefs";
import { seriesVar } from "../lib/theme";
import { useApi, useTime } from "../lib/time";
import { IndicativeNote, RunStateNote, type RunCurrent } from "../components/RunParts";
import { FieldBoard, type FieldNodes } from "../components/FieldBoard";
import { TimeChart, type ChartBand, type ChartLane, type ChartSeries, type Point } from "../components/TimeChart";
import { AggToggle, Legend, NoDataNote, StepNote, aggregated, swatches, useChartWidth, type Agg, type LegendItem } from "../components/ChartParts";
import { Button, EmptyState, ErrorState, Mono, Panel, Segmented, Skeleton, StatusBadge, SCROLL_FOCUS, scrollable, Sep } from "../components/ui";

interface Win { start: number; end: number; step: number; source?: string; no_data_before?: number | null }
interface Wan { node: string; start: number; end: number | null }
interface SensorsResp extends Win {
  rule: { open_below: number; close_above: number } | null; truncated: boolean;
  series: { name: string; arch: string | null; points: Point[] }[];
  valves: { device_id: string; start: number; end: number | null }[];
  wan: Wan[];
}
interface PowerResp extends Win {
  series: { name: string; points: Point[] }[];
  tls: { device_id: string; tls: boolean; start: number; end: number }[];
  energy: { device_id: string; arch: string; tls: boolean; energy_mwh: number; seconds: number; avg_mw: number }[] | null;
  energy_limited?: boolean;
  wan: Wan[];
}
interface NodeEvents { events: { node: string; ts: number; event: string; target: string | null }[] }

type N1Metric = "soil" | "soil30" | "soil_temp";
const N1_METRICS: N1Metric[] = ["soil", "soil30", "soil_temp"];
const N1_KEY: Record<N1Metric, string> = { soil: "field.soil", soil30: "field.soil30", soil_temp: "field.soil_temp" };
type N2Metric = "temp" | "humidity" | "pressure" | "lux" | "rain";
const N2_METRICS: N2Metric[] = ["temp", "humidity", "pressure", "lux", "rain"];
const N2_KEY: Record<N2Metric, string> = { temp: "field.temp", humidity: "field.humidity", pressure: "field.pressure", lux: "field.lux", rain: "field.rain" };
type PowerMetric = "power" | "current" | "voltage";
const POWER_METRICS: PowerMetric[] = ["power", "current", "voltage"];
const POWER_KEY: Record<PowerMetric, string> = { power: "energy.power", current: "energy.current", voltage: "energy.voltage" };

function usePref<T extends string>(key: string, allowed: readonly T[], fallback: T): [T, (v: T) => void] {
  const [v, setV] = useState<T>(() => {
    const s = prefs.get(key);
    return (allowed as readonly string[]).includes(s ?? "") ? (s as T) : fallback;
  });
  return [v, (x: T) => { setV(x); prefs.set(key, x); }];
}

function wanBands(wan: Wan[], label: (node: string) => string): ChartBand[] {
  return wan.map((w) => ({ start: w.start, end: w.end, kind: "wan" as const, label: label(w.node) }));
}

export function FieldView() {
  const { t } = useI18n();
  const { range } = useTime();
  const q = useApi<FieldNodes>("/api/field/nodes");
  const run = useApi<RunCurrent>("/api/run/current");
  const d = q.data;
  const exportLinks: [string, string][] = [
    ["sensors", "export.sensors"], ["events", "export.events"], ["commands", "export.commands"], ["anomalies", "export.anomalies"],
    ["power", "export.power"], ["status", "export.status"], ["results", "export.results"],
  ];
  return (
    <div className="space-y-5">
      <RunStateNote current={run.data} />
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !d ? (
        <Skeleton lines={6} />
      ) : (
        <FieldBoard data={d} />
      )}
      <EventTimeline />
      <SensorPanel<N1Metric> device="n1" title={t("field.n1_title")} metrics={N1_METRICS} keys={N1_KEY} prefKey="n1Metric" fallback="soil" />
      <PowerPanel />
      <SensorPanel<N2Metric> device="n2" title={t("field.n2_title")} metrics={N2_METRICS} keys={N2_KEY} prefKey="n2Metric" fallback="temp" />
      <section aria-label={t("export.label")} className="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface p-4">
        <span className="text-sm text-ink-2">{t("export.label")}</span>
        {exportLinks.map(([name, key]) => (
          <Button key={name} href={buildUrl(`/api/export/${name}.csv`, { range })} icon="download" download>{t(key)}</Button>
        ))}
      </section>
    </div>
  );
}

function EventTimeline() {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const q = useApi<NodeEvents>("/api/field/node-events", { range });
  return (
    <Panel title={t("field.node_events_title")} meta={rangeLabel(t, range)}>
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !q.data ? (
        <Skeleton lines={3} />
      ) : q.data.events.length === 0 ? (
        <EmptyState title={t("field.no_node_events")} />
      ) : (
        <ol className="max-h-64 overflow-y-auto">
          {q.data.events.map((e) => (
            <li key={`${e.node}-${e.ts}-${e.event}-${e.target ?? ""}`} className="flex flex-wrap items-center gap-3 border-b border-line py-2 text-sm last:border-0">
              <span className="num">{fmtDateTime(locale, e.ts)}</span>
              <Mono>{e.target ?? "—"}</Mono>
              <StatusBadge status={e.event === "node_lost" ? "critical" : "good"} label={nodeEventLabel(t, e.event)} />
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

function SensorPanel<M extends string>({ device, title, metrics, keys, prefKey, fallback }: { device: string; title: string; metrics: M[]; keys: Record<M, string>; prefKey: string; fallback: M }) {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const [metric, setMetric] = usePref<M>(prefKey, metrics, fallback);
  const [ref, width] = useChartWidth();
  const [agg, setAgg] = useState<Agg>("avg");
  const q = useApi<SensorsResp>(width ? "/api/field/sensors" : null, { metric, range, points: width, device: [device], agg });
  const d = q.data;
  const isPercent = metric === "soil" || metric === "soil30" || metric === "humidity" || metric === "rain";
  const yFormat = useCallback((v: number) => {
    if (metric === "temp" || metric === "soil_temp") return t("units.celsius", { value: fmtNum(locale, v, 1) });
    if (metric === "pressure") return t("units.hpa", { value: fmtNum(locale, v, 0) });
    if (metric === "lux") return t("units.lux", { value: fmtNum(locale, v, 0) });
    return fmtPct(locale, v, 0);
  }, [metric, locale, t]);
  const series: ChartSeries[] = useMemo(
    () => (d?.series ?? []).map((s, i) => ({ id: s.name, label: t(keys[metric]), colorVar: seriesVar(i), points: s.points })),
    [d, t, keys, metric],
  );
  const lanes: ChartLane[] = useMemo(
    () => (d?.valves ?? []).map((v) => ({ start: v.start, end: v.end, lane: 0, colorVar: seriesVar(2), label: v.device_id })),
    [d],
  );
  const bands = useMemo(() => wanBands(d?.wan ?? [], (node) => t("chart.wan_band", { node })), [d, t]);
  const thresholds = useMemo(() => (d?.rule ? [d.rule.open_below, d.rule.close_above] : []), [d]);
  const legend: LegendItem[] = [
    ...series.map((s) => ({ key: s.id, label: s.label, swatch: swatches.line(s.colorVar) })),
    ...(d?.rule ? [{ key: "thr", label: t("field.rule_value", { open: fmtPct(locale, d.rule.open_below, 0), close: fmtPct(locale, d.rule.close_above, 0) }), swatch: swatches.threshold() }] : []),
    ...(lanes.length ? [{ key: "valve", label: t("field.valve_open_lane"), swatch: swatches.lane() }] : []),
    ...(bands.length ? [{ key: "wan", label: t("field.wan_down_band"), swatch: swatches.wan() }] : []),
  ];
  return (
    <Panel
      title={title}
      meta={<>{rangeLabel(t, range)}{d && <><Sep /><StepNote step={d.step} source={d.source} /></>}</>}
      actions={<div className="flex flex-wrap items-center gap-2">
        {aggregated(d?.step) && <AggToggle value={agg} onChange={setAgg} />}
        <Segmented<M> label={t("field.metric")} hideLabel value={metric} onChange={setMetric} options={metrics.map((m) => ({ value: m, label: t(keys[m]) }))} />
      </div>}
    >
      <div ref={ref}>
        {q.error ? (
          <ErrorState error={q.error} onRetry={q.reload} />
        ) : !d ? (
          <Skeleton height={260} />
        ) : series.length === 0 ? (
          <EmptyState title={t("state.no_data_range")} hint={d.no_data_before ? t("chart.no_data_before", { date: fmtDateTime(locale, d.no_data_before, false) }) : undefined} />
        ) : (
          <>
            <NoDataNote before={d.no_data_before} />
            <TimeChart
              series={series}
              xMin={d.start}
              xMax={d.end + d.step}
              height={260}
              yFormat={yFormat}
              yMin={isPercent ? 0 : undefined}
              yMax={isPercent ? 100 : undefined}
              thresholds={thresholds}
              lanes={lanes}
              bands={bands}
              ariaLabel={t("chart.aria", { title, count: fmtNum(locale, series.length, 0), range: rangeLabel(t, range) })}
            />
            <Legend label={t("chart.legend")} items={legend} />
          </>
        )}
      </div>
    </Panel>
  );
}

function PowerPanel() {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const [metric, setMetric] = usePref<PowerMetric>("powerMetric", POWER_METRICS, "power");
  const [ref, width] = useChartWidth();
  const [agg, setAgg] = useState<Agg>("avg");
  const q = useApi<PowerResp>(width ? "/api/field/power" : null, { metric, range, points: width, device: ["n1"], agg });
  const d = q.data;
  const yFormat = useCallback(
    (v: number) =>
      metric === "power" ? t("units.mw", { value: fmtNum(locale, v, 0) })
        : metric === "current" ? t("units.ma", { value: fmtNum(locale, v, 0) })
          : t("units.volt", { value: fmtNum(locale, v, 2) }),
    [metric, locale, t],
  );
  const series: ChartSeries[] = useMemo(
    () => (d?.series ?? []).map((s) => ({ id: s.name, label: s.name, colorVar: seriesVar(0), points: s.points })),
    [d],
  );
  const bands: ChartBand[] = useMemo(
    () => [
      ...(d?.tls ?? []).filter((m) => m.tls).map((m) => ({ start: m.start, end: m.end, kind: "tls" as const, label: "" })),
      ...wanBands(d?.wan ?? [], (node) => t("chart.wan_band", { node })),
    ],
    [d, t],
  );
  const legend: LegendItem[] = [
    ...series.map((s) => ({ key: s.id, label: s.label, swatch: swatches.line(s.colorVar) })),
    ...(bands.some((b) => b.kind === "tls") ? [{ key: "tls", label: t("energy.tls_band"), swatch: swatches.tls() }] : []),
    ...(bands.some((b) => b.kind === "wan") ? [{ key: "wan", label: t("field.wan_down_band"), swatch: swatches.wan() }] : []),
  ];
  const energy = d?.energy ?? [];
  return (
    <Panel
      title={t("energy.title")}
      meta={<><IndicativeNote />{d && <><Sep /><StepNote step={d.step} source={d.source} /></>}</>}
      actions={<div className="flex flex-wrap items-center gap-2">
        {aggregated(d?.step) && <AggToggle value={agg} onChange={setAgg} />}
        <Segmented<PowerMetric> label={t("energy.metric")} hideLabel value={metric} onChange={setMetric} options={POWER_METRICS.map((m) => ({ value: m, label: t(POWER_KEY[m]) }))} />
      </div>}
    >
      <div ref={ref}>
        {q.error ? (
          <ErrorState error={q.error} onRetry={q.reload} />
        ) : !d ? (
          <Skeleton height={240} />
        ) : series.length === 0 ? (
          <EmptyState title={t("energy.empty")} hint={d.no_data_before ? t("chart.no_data_before", { date: fmtDateTime(locale, d.no_data_before, false) }) : undefined} />
        ) : (
          <>
            <NoDataNote before={d.no_data_before} />
            <TimeChart
              series={series}
              xMin={d.start}
              xMax={d.end + d.step}
              height={240}
              yFormat={yFormat}
              yMin={0}
              bands={bands}
              ariaLabel={t("chart.aria", { title: t(POWER_KEY[metric]), count: fmtNum(locale, series.length, 0), range: rangeLabel(t, range) })}
            />
            <Legend label={t("chart.legend")} items={legend} />
            {d.energy_limited ? <p className="mt-4 text-sm text-ink-2">{t("energy.limited")}</p> : (
            <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 mt-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
              <table className="w-full min-w-[480px] text-sm">
                <caption className="sr-only">{t("energy.summary_title", { range: rangeLabel(t, range) })}</caption>
                <thead>
                  <tr className="border-b border-line text-left text-ink-2">
                    <th scope="col" className="py-2 pr-3 font-semibold">{t("field.arch")}</th>
                    <th scope="col" className="py-2 pr-3 font-semibold">{t("energy.tls")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("energy.energy_mwh")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("energy.duration")}</th>
                    <th scope="col" className="py-2 text-right font-semibold">{t("energy.avg_mw")}</th>
                  </tr>
                </thead>
                <tbody>
                  {energy.map((e) => (
                    <tr key={`${e.device_id}-${e.arch}-${e.tls}`} className="border-t border-line">
                      <td className="py-2 pr-3">{archLabel(t, e.arch)}</td>
                      <td className="py-2 pr-3">{e.tls ? t("energy.tls_on") : t("energy.tls_off")}</td>
                      <td className="num py-2 pr-3 text-right">{fmtNum(locale, e.energy_mwh, 2)}</td>
                      <td className="num py-2 pr-3 text-right">{fmtDuration(t, locale, e.seconds)}</td>
                      <td className="num py-2 text-right">{fmtNum(locale, e.avg_mw, 1)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>)}
          </>
        )}
      </div>
    </Panel>
  );
}
