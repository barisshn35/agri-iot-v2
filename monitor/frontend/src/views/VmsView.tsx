import { useCallback, useMemo, useState } from "react";
import { useI18n } from "../i18n";
import { fmtNum, fmtPct, fmtRate } from "../lib/format";
import { seriesVar } from "../lib/theme";
import { useApi, useTime } from "../lib/time";
import { rangeLabel } from "../lib/labels";
import { prefs } from "../lib/prefs";
import { TimeChart, type ChartSeries, type Point } from "../components/TimeChart";
import { AggToggle, Legend, NoDataNote, StepNote, aggregated, swatches, useChartWidth, type Agg } from "../components/ChartParts";
import { BrokersPanel, ContainersPanel } from "./InfraParts";
import { IngestView } from "./IngestView";
import { RunStateNote, type RunCurrent } from "../components/RunParts";
import { EmptyState, ErrorState, Meter, Mono, Panel, Segmented, Skeleton, StatusBadge, SCROLL_FOCUS, scrollable, Sep } from "../components/ui";

interface VmRow { vm: string; up: boolean | null; cpu: number | null; ram: number | null; net_tx: number | null; net_rx: number | null; offset_ms: number | null; disk: number | null; steal: number | null; freq_ppm: number | null }
interface JobRow { job: string; up: number; total: number }
interface SeriesResp { step: number; rate_window: number; start: number; end: number; source?: string; no_data_before?: number | null; series: { name: string; points: Point[] }[] }
type Metric = "cpu" | "ram" | "net_tx" | "net_rx" | "offset_ms" | "freq_ppm" | "disk" | "steal";
const METRICS: Metric[] = ["cpu", "ram", "net_tx", "net_rx", "offset_ms", "freq_ppm", "disk", "steal"];
const METRIC_KEY: Record<Metric, string> = { cpu: "vm.cpu", ram: "vm.ram", net_tx: "vm.net_tx", net_rx: "vm.net_rx", offset_ms: "vm.offset", freq_ppm: "vm.freq", disk: "vm.disk", steal: "vm.steal" };
const METRIC_LONG: Record<Metric, string> = {
  cpu: "vm.cpu_long", ram: "vm.ram_long", net_tx: "vm.net_tx_long", net_rx: "vm.net_rx_long", offset_ms: "vm.offset_long", freq_ppm: "vm.freq_long", disk: "vm.disk_long", steal: "vm.steal_long",
};

export function VmsView() {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const status = useApi<{ vms: VmRow[] }>("/api/vms");
  const [metric, setMetricState] = useState<Metric>(() => {
    const m = prefs.get("vmMetric");
    return (METRICS as string[]).includes(m ?? "") ? (m as Metric) : "cpu";
  });
  const setMetric = (m: Metric) => {
    setMetricState(m);
    prefs.set("vmMetric", m);
  };
  const [chartRef, width] = useChartWidth();
  const [agg, setAgg] = useState<Agg>("avg");
  const series = useApi<SeriesResp>(width ? "/api/vm/series" : null, { metric, range, points: width, agg });
  const targets = useApi<{ jobs: JobRow[] }>("/api/targets");
  const run = useApi<RunCurrent>("/api/run/current");

  const vmNames = useMemo(() => {
    const names = new Set<string>();
    status.data?.vms.forEach((v) => names.add(v.vm));
    series.data?.series.forEach((s) => names.add(s.name));
    return Array.from(names).sort();
  }, [status.data, series.data]);

  const isPct = metric === "cpu" || metric === "ram" || metric === "disk" || metric === "steal";
  const yFormat = useCallback(
    (v: number) => (isPct ? fmtPct(locale, v, 0) : metric === "offset_ms" ? t("units.ms", { value: fmtNum(locale, v, 2) }) : metric === "freq_ppm" ? t("units.ppm", { value: fmtNum(locale, v, 2) }) : fmtRate(locale, t, v)),
    [isPct, metric, locale, t],
  );
  const chartSeries: ChartSeries[] = useMemo(
    () =>
      (series.data?.series ?? []).map((s) => ({
        id: s.name,
        label: s.name,
        colorVar: seriesVar(vmNames.indexOf(s.name)),
        points: s.points,
      })),
    [series.data, vmNames],
  );

  return (
    <div className="space-y-5">
      <RunStateNote current={run.data} />
      <Panel title={t("vm.status_title")} meta={t("vm.status_meta")}>
        {status.error ? (
          <ErrorState error={status.error} onRetry={status.reload} />
        ) : !status.data ? (
          <Skeleton lines={5} />
        ) : status.data.vms.length === 0 ? (
          <EmptyState title={t("vm.empty")} hint={t("vm.empty_hint")} />
        ) : (
          <>

            <div className="hidden md:block">
              <table className="w-full text-sm">
                <caption className="sr-only">{t("vm.status_title")}</caption>
                <thead>
                  <tr className="border-b border-line text-left text-ink-2">
                    <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.name")}</th>
                    <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.state")}</th>
                    <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.cpu")}</th>
                    <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.ram")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("vm.net_tx")}</th>
                    <th scope="col" className="py-2 text-right font-semibold">{t("vm.net_rx")}</th>
                  </tr>
                </thead>
                <tbody>
                  {status.data.vms.map((v) => (
                    <tr key={v.vm} className="border-b border-line last:border-0">
                      <th scope="row" className="py-2.5 pr-3 text-left font-semibold">
                        <span className="flex items-center gap-2">
                          {swatches.lane(seriesVar(vmNames.indexOf(v.vm)))}
                          <Mono>{v.vm}</Mono>
                        </span>
                      </th>
                      <td className="py-2.5 pr-3">
                        <StatusBadge status={v.up === null ? "neutral" : v.up ? "good" : "critical"} label={v.up === null ? t("vm.no_data") : v.up ? t("vm.up") : t("vm.down")} />
                      </td>
                      <td className="py-2.5 pr-3">
                        <span className="flex items-center gap-2">
                          <Meter value={v.cpu} label={t("vm.cpu")} />
                          <span className="num">{fmtPct(locale, v.cpu)}</span>
                        </span>
                      </td>
                      <td className="py-2.5 pr-3">
                        <span className="flex items-center gap-2">
                          <Meter value={v.ram} label={t("vm.ram")} />
                          <span className="num">{fmtPct(locale, v.ram)}</span>
                        </span>
                      </td>
                      <td className="num py-2.5 pr-3 text-right">{fmtRate(locale, t, v.net_tx)}</td>
                      <td className="num py-2.5 text-right">{fmtRate(locale, t, v.net_rx)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <ul className="grid gap-3 md:hidden">
              {status.data.vms.map((v) => (
                <li key={v.vm} className="rounded-lg bg-surface-2 p-3">
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-2">
                      {swatches.lane(seriesVar(vmNames.indexOf(v.vm)))}
                      <Mono>{v.vm}</Mono>
                    </span>
                    <StatusBadge status={v.up === null ? "neutral" : v.up ? "good" : "critical"} label={v.up === null ? t("vm.no_data") : v.up ? t("vm.up") : t("vm.down")} />
                  </div>
                  <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
                    <dt className="text-ink-2">{t("vm.cpu")}</dt>
                    <dd className="num text-right">{fmtPct(locale, v.cpu)}</dd>
                    <dt className="text-ink-2">{t("vm.ram")}</dt>
                    <dd className="num text-right">{fmtPct(locale, v.ram)}</dd>
                    <dt className="text-ink-2">{t("vm.net_tx")}</dt>
                    <dd className="num text-right">{fmtRate(locale, t, v.net_tx)}</dd>
                    <dt className="text-ink-2">{t("vm.net_rx")}</dt>
                    <dd className="num text-right">{fmtRate(locale, t, v.net_rx)}</dd>
                  </dl>
                </li>
              ))}
            </ul>
          </>
        )}
      </Panel>

      <Panel
        title={t("vm.chart_title")}
        meta={
          <>
            {rangeLabel(t, range)}
            {series.data && (
              <>
                <Sep />
                <StepNote step={series.data.step} source={series.data.source}
                  rateWindow={metric === "ram" || metric === "disk" || metric === "offset_ms" || metric === "freq_ppm" || series.data.source === "summary" ? undefined : series.data.rate_window} />
              </>
            )}
          </>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {aggregated(series.data?.step) && <AggToggle value={agg} onChange={setAgg} />}
            <Segmented<Metric>
              label={t("vm.metric")}
              hideLabel
              value={metric}
              onChange={setMetric}
              options={METRICS.map((m) => ({ value: m, label: t(METRIC_KEY[m]) }))}
            />
          </div>
        }
      >
        <div ref={chartRef}>
          {series.error ? (
            <ErrorState error={series.error} onRetry={series.reload} />
          ) : !series.data ? (
            <Skeleton height={280} />
          ) : (
            <>
              <NoDataNote before={series.data.no_data_before} />
              <TimeChart
                series={chartSeries}
                xMin={series.data.start}
                xMax={series.data.end}
                height={280}
                yFormat={yFormat}
                yMin={metric === "offset_ms" || metric === "freq_ppm" ? undefined : 0}
                yMax={isPct ? 100 : undefined}
                ariaLabel={t("chart.aria", { title: t(METRIC_LONG[metric]), count: fmtNum(locale, chartSeries.length, 0), range: rangeLabel(t, range) })}
              />
              <Legend
                label={t("chart.legend")}
                items={chartSeries.map((s) => ({ key: s.id, label: s.label, swatch: swatches.line(s.colorVar) }))}
              />
            </>
          )}
        </div>
      </Panel>

      <Panel title={t("targets.title")} meta={t("targets.meta")}>
        {targets.error ? (
          <ErrorState error={targets.error} onRetry={targets.reload} />
        ) : !targets.data ? (
          <Skeleton lines={4} />
        ) : targets.data.jobs.length === 0 ? (
          <EmptyState title={t("targets.empty")} hint={t("targets.empty_hint")} />
        ) : (
          <table className="w-full text-sm">
            <caption className="sr-only">{t("targets.title")}</caption>
            <thead>
              <tr className="border-b border-line text-left text-ink-2">
                <th scope="col" className="py-2 pr-3 font-semibold">{t("targets.job")}</th>
                <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.state")}</th>
                <th scope="col" className="py-2 text-right font-semibold">{t("targets.up_total")}</th>
              </tr>
            </thead>
            <tbody>
              {targets.data.jobs.map((j) => (
                <tr key={j.job} className="border-b border-line last:border-0">
                  <th scope="row" className="py-2 pr-3 text-left font-semibold"><Mono>{j.job}</Mono></th>
                  <td className="py-2 pr-3">
                    <StatusBadge status={j.up === j.total ? "good" : "critical"} label={j.up === j.total ? t("vm.up") : t("vm.down")} />
                  </td>
                  <td className="num py-2 text-right">{t("targets.count", { up: fmtNum(locale, j.up, 0), total: fmtNum(locale, j.total, 0) })}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>

      {status.data && status.data.vms.length > 0 && (
        <Panel title={t("vm.health_title")} meta={t("vm.health_meta")}>
          <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
            <table className="w-full min-w-[420px] text-sm">
              <caption className="sr-only">{t("vm.health_title")}</caption>
              <thead>
                <tr className="border-b border-line text-left text-ink-2">
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.name")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("vm.offset")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("vm.freq")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("vm.disk")}</th>
                  <th scope="col" className="py-2 text-right font-semibold">{t("vm.steal")}</th>
                </tr>
              </thead>
              <tbody>
                {status.data.vms.map((v) => (
                  <tr key={v.vm} className="border-b border-line last:border-0">
                    <th scope="row" className="py-2 pr-3 text-left font-semibold"><Mono>{v.vm}</Mono></th>
                    <td className="num py-2 pr-3 text-right">{v.offset_ms === null ? "—" : t("units.ms", { value: fmtNum(locale, v.offset_ms, 2) })}</td>
                    <td className="num py-2 pr-3 text-right">{v.freq_ppm === null ? "—" : t("units.ppm", { value: fmtNum(locale, v.freq_ppm, 2) })}</td>
                    <td className="num py-2 pr-3 text-right">{fmtPct(locale, v.disk, 0)}</td>
                    <td className="num py-2 text-right">{fmtPct(locale, v.steal, 1)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      )}
      <BrokersPanel />
      <ContainersPanel />
      <IngestView />
    </div>
  );
}
