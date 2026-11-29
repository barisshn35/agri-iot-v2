import { useCallback, useMemo, useState } from "react";
import { useI18n } from "../i18n";
import { DASH } from "../lib/fieldfmt";
import { fmtRate } from "../lib/format";
import { rangeLabel, wanLabel } from "../lib/labels";
import { useApi, useTime } from "../lib/time";
import { AggToggle, Legend, NoDataNote, StepNote, aggregated, fallbackWidth, swatches, useChartWidth, type Agg } from "../components/ChartParts";
import { RunStateNote, type RunCurrent } from "../components/RunParts";
import { TimeChart, type ChartSeries, type Point } from "../components/TimeChart";
import { EmptyState, ErrorState, Mono, Panel, Sep, Skeleton, StatusBadge } from "../components/ui";

interface NetworkResp {
  available: boolean;
  profile: { expected: string | null; actual: string | null; match: boolean | null };
  wan: Record<"wan-a" | "wan-b", { tx: number | null; rx: number | null }>;
  wan_state: string | null;
  series: { start: number; end: number; step: number; source?: string; no_data_before?: number | null; series: { name: string; points: Point[] }[] } | null;
  profile_check: { run_id: string | null; profile: string | null; status: string } | null;
}

const LINE: Record<string, { colorVar: string; dash?: number[] }> = {
  "wan-a tx": { colorVar: "--l-wan-a" },
  "wan-a rx": { colorVar: "--l-wan-a", dash: [6, 4] },
  "wan-b tx": { colorVar: "--l-wan-b" },
  "wan-b rx": { colorVar: "--l-wan-b", dash: [6, 4] },
};

function Figure({ label, value, swatch }: { label: string; value: string; swatch?: string }) {
  return (
    <div className="min-w-0 px-4 py-3">
      <dt className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">
        {swatch && <span aria-hidden="true" className={`swatch inline-block h-1.5 w-5 rounded-full ${swatch}`} />}
        {label}
      </dt>
      <dd className={`num mt-1 text-2xl font-extrabold leading-tight ${value === DASH ? "text-muted" : "text-ink"}`}>{value}</dd>
    </div>
  );
}

export function NetworkView() {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const [chartRef, width] = useChartWidth();
  const [agg, setAgg] = useState<Agg>("avg");
  const q = useApi<NetworkResp>("/api/network", { range, points: width || fallbackWidth(), agg });
  const run = useApi<RunCurrent>("/api/run/current");
  const d = q.data;
  const rate = useCallback((v: number | null) => (v === null ? DASH : fmtRate(locale, t, v)), [locale, t]);
  const chartSeries: ChartSeries[] = useMemo(
    () => (d?.series?.series ?? []).map((s) => ({ id: s.name, label: s.name, colorVar: LINE[s.name]?.colorVar ?? "--s1", dash: LINE[s.name]?.dash, points: s.points })),
    [d],
  );
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (!d) return <Skeleton lines={6} />;
  const match = d.profile.match;
  const check = d.profile_check;
  return (
    <div className="space-y-4">
      <RunStateNote current={run.data} />
      {!d.available && <EmptyState title={t("errors.prometheus_unavailable")} />}
      <section aria-labelledby="profile-title" className="grid gap-4 rounded-xl border border-line bg-surface p-4 lg:grid-cols-[minmax(0,1fr)_auto]">
        <div>
          <h2 id="profile-title" className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{t("network.profile_title")}</h2>
          <dl className="mt-2 grid grid-cols-2 gap-6 sm:grid-cols-3">
            <div><dt className="text-sm text-ink-2">{t("network.profile_expected")}</dt><dd className="text-2xl font-extrabold text-ink">{d.profile.expected ?? DASH}</dd></div>
            <div><dt className="text-sm text-ink-2">{t("network.profile_actual")}</dt><dd className="text-2xl font-extrabold text-ink">{d.profile.actual ?? DASH}</dd></div>
            <div><dt className="text-sm text-ink-2">{t("overview.wan")}</dt><dd className="text-2xl font-extrabold text-ink">{d.wan_state ? wanLabel(t, d.wan_state) : DASH}</dd></div>
          </dl>
        </div>
        <div className="flex flex-col items-start gap-2 lg:items-end">
          {match === null ? (
            <StatusBadge status="neutral" label={t("network.profile_unknown")} />
          ) : match ? (
            <StatusBadge status="good" label={t("network.profile_match")} />
          ) : (
            <StatusBadge status="critical" label={t("network.profile_mismatch")} />
          )}
          <p className="text-sm text-ink-2">
            {check ? (
              <>
                {t("network.last_check")} <Mono>{check.run_id ?? DASH}</Mono>{" "}
                <StatusBadge status={check.status === "pass" ? "good" : check.status === "fail" ? "critical" : "neutral"} label={check.status} />
              </>
            ) : t("network.no_check")}
          </p>
        </div>
      </section>
      <dl className="grid grid-cols-2 divide-line overflow-hidden rounded-xl border border-line bg-surface lg:grid-cols-4 lg:divide-x">
        <Figure label={t("network.wan_a_tx")} value={rate(d.wan["wan-a"].tx)} swatch="bg-l-wan-a" />
        <Figure label={t("network.wan_a_rx")} value={rate(d.wan["wan-a"].rx)} swatch="bg-l-wan-a" />
        <Figure label={t("network.wan_b_tx")} value={rate(d.wan["wan-b"].tx)} swatch="bg-l-wan-b" />
        <Figure label={t("network.wan_b_rx")} value={rate(d.wan["wan-b"].rx)} swatch="bg-l-wan-b" />
      </dl>
      <Panel title={t("network.chart_title")}
        meta={<>{rangeLabel(t, range)}{d.series && <><Sep /><StepNote step={d.series.step} source={d.series.source} /></>}</>}
        actions={aggregated(d.series?.step) ? <AggToggle value={agg} onChange={setAgg} /> : undefined}>
        <div ref={chartRef}>
          {!d.series ? (
            <EmptyState title={t("errors.prometheus_unavailable")} />
          ) : (
            <>
              <NoDataNote before={d.series.no_data_before} />
              <TimeChart series={chartSeries} xMin={d.series.start} xMax={d.series.end} height={280} yMin={0}
                yFormat={(v) => fmtRate(locale, t, v)} ariaLabel={t("network.chart_title")} />
              <Legend label={t("chart.legend")} items={chartSeries.map((s) => ({ key: s.id, label: s.label, swatch: swatches.line(s.colorVar) }))} />
            </>
          )}
        </div>
      </Panel>
      <p className="text-sm text-muted">{t("network.counted_note")}</p>
    </div>
  );
}
