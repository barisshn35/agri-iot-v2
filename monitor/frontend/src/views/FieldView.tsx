import { useCallback, useMemo, useState } from "react";
import { useI18n, type T } from "../i18n";
import { buildUrl } from "../lib/api";
import { fmtDateTime, fmtDuration, fmtFixed, fmtInt, fmtNum, fmtPct } from "../lib/format";
import { actionLabel, archLabel, nodeEventLabel, rangeLabel, reasonLabel, sourceLabel, wanLabel } from "../lib/labels";
import { prefs } from "../lib/prefs";
import { ARCH_DASH, seriesVar } from "../lib/theme";
import { useApi, useTime, type ApiState } from "../lib/time";
import { TimeChart, type ChartBand, type ChartLane, type ChartMarker, type ChartSeries, type Point } from "../components/TimeChart";
import { Legend, StepNote, swatches, useChartWidth, type LegendItem } from "../components/ChartParts";
import { Button, EmptyState, ErrorState, Icon, Mono, Panel, Segmented, Skeleton, StatusBadge } from "../components/ui";

type Arch = "all" | "edge" | "fog" | "cloud";
const ARCHES: Arch[] = ["all", "edge", "fog", "cloud"];

interface DeviceRow {
  device_id: string; arch: string; source: string; ts: number; age_s: number; stale: boolean;
  soil_moisture: number; temp_c: number; humidity: number; interval_s: number | null; valve: string | null;
  soil_moisture_30: number | null; soil_temp_c: number | null; pressure_hpa: number | null; lux: number | null; rain: number | null;
}
interface NodeRow {
  node: string; ts: number; wan_state: string; queue_len: number; stale: boolean; lost: boolean;
  uptime_s: number | null; buffer_len: number | null; wifi_rssi: number | null;
}
interface DevicesResp {
  devices: DeviceRow[]; total: number; limit: number; nodes: NodeRow[];
  known: { device_id: string; arch: string }[]; stale_after: number;
}
interface Win { start: number; end: number; step: number }
interface Wan { node: string; start: number; end: number | null }
interface SensorsResp extends Win {
  rule: { open_below: number; close_above: number } | null; truncated: boolean;
  series: { name: string; arch: string | null; points: Point[] }[];
  anomalies: { device_id: string; ts: number; bucket: number; value: number | null; score: number }[];
  valves: { device_id: string; start: number; end: number | null }[];
  wan: Wan[];
}
interface EventsResp extends Win {
  events: { device_id: string; arch: string; ts: number; action: string; reason: string; decision_ms: number }[];
  limit: number; commands: number; confirmed: number;
}
interface PowerResp extends Win {
  truncated: boolean;
  series: { name: string; points: Point[] }[];
  tls: { device_id: string; tls: boolean; start: number; end: number }[];
  energy: { device_id: string; arch: string; tls: boolean; energy_mwh: number; seconds: number; avg_mw: number }[];
  wan: Wan[];
}
interface ResilienceResp extends Win {
  series: { name: string; points: Point[] }[];
  truncated: boolean;
  wan: Wan[];
  outages: { nodes: string[]; start: number; end: number | null; duration_s: number; events: Record<string, number> }[];
  node_events: { node: string; ts: number; event: string; target: string | null }[];
}

type SensorMetric = "soil" | "soil30" | "temp" | "soil_temp" | "humidity" | "pressure" | "lux" | "rain";
const SENSOR_METRICS: SensorMetric[] = ["soil", "soil30", "temp", "soil_temp", "humidity", "pressure", "lux", "rain"];
const SENSOR_KEY: Record<SensorMetric, string> = {
  soil: "field.soil", soil30: "field.soil30", temp: "field.temp", soil_temp: "field.soil_temp",
  humidity: "field.humidity", pressure: "field.pressure", lux: "field.lux", rain: "field.rain",
};
const PERCENT_METRICS: SensorMetric[] = ["soil", "soil30", "humidity", "rain"];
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

export function FieldView() {
  const { t, lang } = useI18n();
  const { range } = useTime();
  const [arch, setArch] = usePref<Arch>("fieldArch", ARCHES, "all");
  const [devices, setDevicesState] = useState<string[]>(() => prefs.getJSON<string[]>("fieldDevices", []).filter((d) => typeof d === "string").slice(0, 20));
  const setDevices = (d: string[]) => {
    setDevicesState(d);
    prefs.setJSON("fieldDevices", d);
  };
  const filter = { arch: arch === "all" ? undefined : arch, device: devices };
  const status = useApi<DevicesResp>("/api/field/devices", filter);

  const known = useMemo(() => status.data?.known ?? [], [status.data]);
  const colorOf = useCallback(
    (id: string) => {
      const i = known.findIndex((k) => k.device_id === id);
      return seriesVar(i < 0 ? 0 : i);
    },
    [known],
  );

  const exportQuery = { range, arch: filter.arch, device: devices, lang };

  return (
    <div className="space-y-5">

      <section aria-label={t("field.filters")} className="rounded-xl border border-line bg-surface p-4">
        <div className="flex flex-wrap items-start gap-x-6 gap-y-3">
          <Segmented<Arch>
            label={t("field.arch_filter")}
            value={arch}
            onChange={setArch}
            options={ARCHES.map((a) => ({ value: a, label: archLabel(t, a) }))}
          />
          <DeviceFilter known={known} selected={devices} onChange={setDevices} colorOf={colorOf} />
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-line pt-3">
          <span className="text-sm text-ink-2">{t("export.label")}</span>
          <Button href={buildUrl("/api/export/sensors.csv", exportQuery)} icon="download" download>{t("export.sensors")}</Button>
          <Button href={buildUrl("/api/export/events.csv", exportQuery)} icon="download" download>{t("export.events")}</Button>
          <Button href={buildUrl("/api/export/commands.csv", exportQuery)} icon="download" download>{t("export.commands")}</Button>
          <Button href={buildUrl("/api/export/anomalies.csv", exportQuery)} icon="download" download>{t("export.anomalies")}</Button>
          <Button href={buildUrl("/api/export/power.csv", exportQuery)} icon="download" download>{t("export.power")}</Button>
          <Button href={buildUrl("/api/export/status.csv", { range, lang })} icon="download" download>{t("export.status")}</Button>
        </div>
      </section>

      <LiveStatus state={status} colorOf={colorOf} />
      <SensorPanel filter={filter} colorOf={colorOf} />
      <EventsPanel filter={filter} />
      <EnergyPanel filter={filter} colorOf={colorOf} />
      <ResiliencePanel filter={filter} />
    </div>
  );
}

function DeviceFilter({
  known, selected, onChange, colorOf,
}: { known: { device_id: string; arch: string }[]; selected: string[]; onChange: (d: string[]) => void; colorOf: (id: string) => string }) {
  const { t } = useI18n();
  const toggle = (id: string) => onChange(selected.includes(id) ? selected.filter((d) => d !== id) : [...selected, id].slice(0, 20));
  return (
    <fieldset className="w-full min-w-0 lg:w-auto lg:flex-1">
      <legend className="mb-1.5 text-sm text-ink-2">{t("field.device_filter")}</legend>
      <div className="flex max-h-44 flex-wrap gap-1.5 overflow-y-auto">
        <button
          type="button"
          aria-pressed={selected.length === 0}
          onClick={() => onChange([])}
          className={`flex min-h-9 items-center gap-1.5 rounded-full px-3 text-sm transition-colors duration-150 ${
            selected.length === 0 ? "bg-surface-3 font-medium text-ink ring-1 ring-line-strong" : "bg-surface-2 text-ink-2 hover:text-ink"
          }`}
        >
          {selected.length === 0 && <Icon name="check" size={14} />}
          {t("field.all_devices")}
        </button>
        {known.map((k) => {
          const on = selected.includes(k.device_id);
          return (
            <button
              key={k.device_id}
              type="button"
              aria-pressed={on}
              onClick={() => toggle(k.device_id)}
              className={`flex min-h-9 max-w-full items-center gap-1.5 rounded-full px-3 text-sm transition-colors duration-150 ${
                on ? "bg-surface-3 text-ink ring-1 ring-line-strong" : "bg-surface-2 text-ink-2 hover:text-ink"
              }`}
            >
              {on && <Icon name="check" size={14} />}
              {swatches.lane(colorOf(k.device_id))}
              <Mono>{k.device_id}</Mono>
            </button>
          );
        })}
        {known.length === 0 && <span className="text-sm text-muted">{t("field.no_devices_yet")}</span>}
      </div>
    </fieldset>
  );
}

function LiveStatus({ state, colorOf }: { state: ApiState<DevicesResp>; colorOf: (id: string) => string }) {
  const { t, locale } = useI18n();
  const d = state.data;
  return (
    <Panel
      title={t("field.live_title")}
      meta={d ? t("field.live_meta", { seconds: fmtInt(locale, d.stale_after) }) : undefined}
    >
      {state.error ? (
        <ErrorState error={state.error} onRetry={state.reload} />
      ) : !d ? (
        <Skeleton lines={4} />
      ) : (
        <>
          {d.nodes.length > 0 && (
            <ul aria-label={t("field.nodes")} className="mb-4 flex flex-wrap gap-2">
              {d.nodes.map((n) => (
                <li key={n.node} className="flex flex-wrap items-center gap-2 rounded-lg bg-surface-2 px-3 py-1.5 text-sm">
                  <Mono>{n.node}</Mono>
                  <StatusBadge
                    status={n.wan_state === "up" ? "good" : "critical"}
                    icon={n.wan_state === "down" ? "wifiOff" : undefined}
                    label={t("field.wan_state", { state: wanLabel(t, n.wan_state) })}
                  />
                  {n.lost && <StatusBadge status="critical" label={t("field.node_lost")} />}
                  {n.stale && <StatusBadge status="neutral" label={t("state.stale")} />}
                  <span className="num text-ink-2">{t("field.queue_len", { count: fmtInt(locale, n.queue_len) })}</span>
                  {n.buffer_len !== null && <span className="num text-ink-2">{t("field.buffer_len", { count: fmtInt(locale, n.buffer_len) })}</span>}
                  {n.uptime_s !== null && <span className="num text-ink-2">{t("field.uptime", { age: fmtDuration(t, locale, n.uptime_s) })}</span>}
                  {n.wifi_rssi !== null && <span className="num text-ink-2">{t("units.dbm", { value: fmtNum(locale, n.wifi_rssi, 0) })}</span>}
                </li>
              ))}
            </ul>
          )}
          {d.devices.length === 0 ? (
            <EmptyState title={t("field.empty_devices")} hint={t("field.empty_devices_hint")} />
          ) : (
            <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
              <table className="w-full min-w-[760px] text-sm">
                <caption className="sr-only">{t("field.live_title")}</caption>
                <thead>
                  <tr className="border-b border-line text-left text-ink-2">
                    <th scope="col" className="py-2 pr-3 font-medium">{t("field.device")}</th>
                    <th scope="col" className="py-2 pr-3 font-medium">{t("field.arch")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("field.soil")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("field.temp")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("field.humidity")}</th>
                    <th scope="col" className="py-2 pr-3 font-medium">{t("field.extra")}</th>
                    <th scope="col" className="py-2 pr-3 font-medium">{t("field.valve")}</th>
                    <th scope="col" className="py-2 font-medium">{t("field.last_seen")}</th>
                  </tr>
                </thead>
                <tbody>
                  {d.devices.map((r) => (
                    <tr key={r.device_id} className="border-b border-line align-top last:border-0">
                      <th scope="row" className="py-2.5 pr-3 text-left font-medium">
                        <span className="flex items-center gap-2">
                          {swatches.lane(colorOf(r.device_id))}
                          <Mono>{r.device_id}</Mono>
                        </span>
                        <span className="block text-xs font-normal text-muted">{sourceLabel(t, r.source)}</span>
                      </th>
                      <td className="py-2.5 pr-3">{archLabel(t, r.arch)}</td>
                      <td className="num py-2.5 pr-3 text-right">{fmtPct(locale, r.soil_moisture)}</td>
                      <td className="num py-2.5 pr-3 text-right">{t("units.celsius", { value: fmtFixed(locale, r.temp_c, 1) })}</td>
                      <td className="num py-2.5 pr-3 text-right">{fmtPct(locale, r.humidity)}</td>
                      <td className="num py-2.5 pr-3 text-ink-2">{extraReadings(t, locale, r) || "–"}</td>
                      <td className="py-2.5 pr-3">{r.valve ? actionLabel(t, r.valve) : "–"}</td>
                      <td className="py-2.5">
                        <div className="flex flex-col items-start gap-1">
                          <span className="num">{fmtDateTime(locale, r.ts)}</span>
                          {r.stale ? (
                            <StatusBadge status="warning" label={t("field.stale_for", { age: fmtDuration(t, locale, r.age_s) })} />
                          ) : (
                            <StatusBadge status="good" label={t("field.fresh")} />
                          )}
                          {r.interval_s !== null && r.interval_s >= 10 && (
                            <span className="text-xs text-muted">{t("field.sparse_interval", { interval: fmtDuration(t, locale, r.interval_s) })}</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {d.total > d.devices.length && (
                <p className="mt-2 text-sm text-muted">{t("field.devices_limited", { shown: fmtInt(locale, d.devices.length), total: fmtInt(locale, d.total) })}</p>
              )}
            </div>
          )}
        </>
      )}
    </Panel>
  );
}

function extraReadings(t: T, locale: string, r: DeviceRow): string {
  const parts: string[] = [];
  if (r.soil_moisture_30 !== null) parts.push(t("field.extra_soil30", { value: fmtPct(locale, r.soil_moisture_30) }));
  if (r.soil_temp_c !== null) parts.push(t("field.extra_soil_temp", { value: fmtFixed(locale, r.soil_temp_c, 1) }));
  if (r.pressure_hpa !== null) parts.push(t("units.hpa", { value: fmtNum(locale, r.pressure_hpa, 0) }));
  if (r.lux !== null) parts.push(t("units.lux", { value: fmtNum(locale, r.lux, 0) }));
  if (r.rain !== null) parts.push(t("field.extra_rain", { value: fmtPct(locale, r.rain, 0) }));
  return parts.join(" · ");
}

type Filter = { arch?: string; device: string[] };

function SensorPanel({ filter, colorOf }: { filter: Filter; colorOf: (id: string) => string }) {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const [metric, setMetric] = usePref<SensorMetric>("sensorMetric", SENSOR_METRICS, "soil");
  const [ref, width] = useChartWidth();
  const q = useApi<SensorsResp>("/api/field/sensors", { metric, range, points: width, ...filter });
  const d = q.data;

  const yFormat = useCallback(
    (v: number) => {
      if (metric === "temp" || metric === "soil_temp") return t("units.celsius", { value: fmtNum(locale, v, 1) });
      if (metric === "pressure") return t("units.hpa", { value: fmtNum(locale, v, 0) });
      if (metric === "lux") return t("units.lux", { value: fmtNum(locale, v, 0) });
      return fmtPct(locale, v, 0);
    },
    [metric, locale, t],
  );
  const series: ChartSeries[] = useMemo(
    () => (d?.series ?? []).map((s) => ({
      id: s.name, label: s.arch ? `${s.name} · ${archLabel(t, s.arch)}` : s.name, colorVar: colorOf(s.name),
      dash: ARCH_DASH[s.arch ?? ""] ?? [], points: s.points,
    })),
    [d, colorOf, t],
  );
  const lanes: ChartLane[] = useMemo(() => {
    const ids = series.map((s) => s.id);
    return (d?.valves ?? []).map((v) => ({
      start: v.start, end: v.end, lane: Math.max(0, ids.indexOf(v.device_id)), colorVar: colorOf(v.device_id),
      label: v.device_id,
    }));
  }, [d, series, colorOf]);
  const bands: ChartBand[] = useMemo(
    () => wanBands(d?.wan ?? [], t),
    [d, t],
  );
  const markers: ChartMarker[] = useMemo(
    () => (d?.anomalies ?? []).filter((a) => a.value !== null).map((a) => ({
      t: a.bucket, v: a.value as number,
      label: t("chart.anomaly_at", { device: a.device_id, score: fmtNum(locale, a.score, 3) }),
    })),
    [d, t, locale],
  );
  const thresholds = useMemo(
    () => (d?.rule ? [d.rule.open_below, d.rule.close_above] : []),
    [d],
  );
  const isPercent = PERCENT_METRICS.includes(metric);

  const legend: LegendItem[] = [
    ...series.map((s) => ({ key: s.id, label: s.label, swatch: swatches.line(s.colorVar, s.dash) })),
    ...(d?.rule ? [{
      key: "thr",
      label: t("field.rule_value", { open: fmtPct(locale, d.rule.open_below, 0), close: fmtPct(locale, d.rule.close_above, 0) }),
      swatch: swatches.threshold(),
    }] : []),
    ...(lanes.length ? [{ key: "valve", label: t("field.valve_open_lane"), swatch: swatches.lane() }] : []),
    ...(markers.length ? [{ key: "anom", label: t("field.anomaly_marker"), swatch: swatches.anomaly() }] : []),
    ...(bands.length ? [{ key: "wan", label: t("field.wan_down_band"), swatch: swatches.wan() }] : []),
  ];

  return (
    <Panel
      title={t("field.sensor_title")}
      meta={<>{rangeLabel(t, range)}{d && <>{" · "}<StepNote step={d.step} /></>}</>}
      actions={
        <Segmented<SensorMetric>
          label={t("field.metric")}
          hideLabel
          value={metric}
          onChange={setMetric}
          options={SENSOR_METRICS.map((m) => ({ value: m, label: t(SENSOR_KEY[m]) }))}
        />
      }
    >
      <div ref={ref}>
        {q.error ? (
          <ErrorState error={q.error} onRetry={q.reload} />
        ) : !d ? (
          <Skeleton height={300} />
        ) : (
          <>
            <TimeChart
              series={series}
              xMin={d.start}
              xMax={d.end + d.step}
              height={300}
              yFormat={yFormat}
              yMin={isPercent ? 0 : undefined}
              yMax={isPercent ? 100 : undefined}
              thresholds={thresholds}
              lanes={lanes}
              bands={bands}
              markers={markers}
              ariaLabel={t("chart.aria", { title: t(SENSOR_KEY[metric]), count: fmtNum(locale, series.length, 0), range: rangeLabel(t, range) })}
            />
            <Legend label={t("chart.legend")} items={legend} />
            {d.truncated && <p className="mt-2 text-sm text-ink-2">{t("chart.truncated")}</p>}
          </>
        )}
      </div>
    </Panel>
  );
}

function EventsPanel({ filter }: { filter: Filter }) {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const q = useApi<EventsResp>("/api/field/events", { range, ...filter });
  const d = q.data;
  return (
    <Panel title={t("events.title")} meta={rangeLabel(t, range)}>
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !d ? (
        <Skeleton lines={4} />
      ) : d.events.length === 0 ? (
        <EmptyState title={t("events.empty")} />
      ) : (
        <>
          {d.commands > 0 && (
            <p className="num mb-3 text-sm text-ink-2">{t("events.commands", { commands: fmtInt(locale, d.commands), confirmed: fmtInt(locale, d.confirmed) })}</p>
          )}
          <div className="max-h-[420px] overflow-auto rounded-lg border border-line">
            <table className="w-full min-w-[560px] text-sm">
              <caption className="sr-only">{t("events.title")}</caption>
              <thead className="sticky top-0 bg-surface-2">
                <tr className="text-left text-ink-2">
                  <th scope="col" className="px-3 py-2 font-medium">{t("events.time")}</th>
                  <th scope="col" className="px-3 py-2 font-medium">{t("field.device")}</th>
                  <th scope="col" className="px-3 py-2 font-medium">{t("field.arch")}</th>
                  <th scope="col" className="px-3 py-2 font-medium">{t("events.event")}</th>
                  <th scope="col" className="px-3 py-2 text-right font-medium">{t("events.decision_ms")}</th>
                </tr>
              </thead>
              <tbody>
                {d.events.map((e, i) => (
                  <tr key={`${e.device_id}-${e.ts}-${e.action}-${i}`} className="border-t border-line">
                    <td className="num px-3 py-2">{fmtDateTime(locale, e.ts)}</td>
                    <td className="px-3 py-2"><Mono>{e.device_id}</Mono></td>
                    <td className="px-3 py-2">{archLabel(t, e.arch)}</td>
                    <td className="px-3 py-2">
                      <StatusBadge
                        status={e.action === "open" ? "good" : "neutral"}
                        icon="drop"
                        label={`${actionLabel(t, e.action)} · ${reasonLabel(t, e.reason)}`}
                      />
                    </td>
                    <td className="num px-3 py-2 text-right">{t("units.ms", { value: fmtNum(locale, e.decision_ms, 1) })}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {d.events.length >= d.limit && <p className="mt-2 text-sm text-muted">{t("events.limited", { count: fmtInt(locale, d.limit) })}</p>}
        </>
      )}
    </Panel>
  );
}

function EnergyPanel({ filter, colorOf }: { filter: Filter; colorOf: (id: string) => string }) {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const [metric, setMetric] = usePref<PowerMetric>("powerMetric", POWER_METRICS, "power");
  const [ref, width] = useChartWidth();
  const q = useApi<PowerResp>("/api/field/power", { metric, range, points: width, ...filter });
  const d = q.data;
  const yFormat = useCallback(
    (v: number) =>
      metric === "power" ? t("units.mw", { value: fmtNum(locale, v, 0) })
        : metric === "current" ? t("units.ma", { value: fmtNum(locale, v, 0) })
          : t("units.volt", { value: fmtNum(locale, v, 2) }),
    [metric, locale, t],
  );
  const series: ChartSeries[] = useMemo(
    () => (d?.series ?? []).map((s) => ({ id: s.name, label: s.name, colorVar: colorOf(s.name), points: s.points })),
    [d, colorOf],
  );
  const bands: ChartBand[] = useMemo(
    () => [
      ...(d?.tls ?? []).filter((m) => m.tls).map((m) => ({ start: m.start, end: m.end, kind: "tls" as const, label: "" })),
      ...wanBands(d?.wan ?? [], t),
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
      meta={<>{t("energy.meta")}{d && <>{" · "}<StepNote step={d.step} /></>}</>}
      actions={
        <Segmented<PowerMetric>
          label={t("energy.metric")}
          hideLabel
          value={metric}
          onChange={setMetric}
          options={POWER_METRICS.map((m) => ({ value: m, label: t(POWER_KEY[m]) }))}
        />
      }
    >
      <div ref={ref}>
        {q.error ? (
          <ErrorState error={q.error} onRetry={q.reload} />
        ) : !d ? (
          <Skeleton height={260} />
        ) : (
          <>
            <TimeChart
              series={series}
              xMin={d.start}
              xMax={d.end + d.step}
              height={260}
              yFormat={yFormat}
              yMin={0}
              bands={bands}
              ariaLabel={t("chart.aria", { title: t(POWER_KEY[metric]), count: fmtNum(locale, series.length, 0), range: rangeLabel(t, range) })}
            />
            <Legend label={t("chart.legend")} items={legend} />
            <h3 className="mb-2 mt-5 font-medium text-ink">{t("energy.summary_title", { range: rangeLabel(t, range) })}</h3>
            {energy.length === 0 ? (
              <EmptyState title={t("energy.empty")} />
            ) : (
              <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
                <table className="w-full min-w-[560px] text-sm">
                  <caption className="sr-only">{t("energy.summary_title", { range: rangeLabel(t, range) })}</caption>
                  <thead>
                    <tr className="border-b border-line text-left text-ink-2">
                      <th scope="col" className="py-2 pr-3 font-medium">{t("field.device")}</th>
                      <th scope="col" className="py-2 pr-3 font-medium">{t("field.arch")}</th>
                      <th scope="col" className="py-2 pr-3 font-medium">{t("energy.tls")}</th>
                      <th scope="col" className="py-2 pr-3 text-right font-medium">{t("energy.energy_mwh")}</th>
                      <th scope="col" className="py-2 pr-3 text-right font-medium">{t("energy.duration")}</th>
                      <th scope="col" className="py-2 text-right font-medium">{t("energy.avg_mw")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {energy.map((e) => (
                      <tr key={`${e.device_id}-${e.arch}-${e.tls}`} className="border-t border-line">
                        <th scope="row" className="py-2 pr-3 text-left font-medium">
                          <span className="flex items-center gap-2">{swatches.lane(colorOf(e.device_id))}<Mono>{e.device_id}</Mono></span>
                        </th>
                        <td className="py-2 pr-3">{archLabel(t, e.arch)}</td>
                        <td className="py-2 pr-3">{e.tls ? t("energy.tls_on") : t("energy.tls_off")}</td>
                        <td className="num py-2 pr-3 text-right">{fmtNum(locale, e.energy_mwh, 2)}</td>
                        <td className="num py-2 pr-3 text-right">{fmtDuration(t, locale, e.seconds)}</td>
                        <td className="num py-2 text-right">{fmtNum(locale, e.avg_mw, 1)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
    </Panel>
  );
}

function ResiliencePanel({ filter }: { filter: Filter }) {
  const { t, locale } = useI18n();
  const { range } = useTime();
  const [ref, width] = useChartWidth();
  const q = useApi<ResilienceResp>("/api/field/resilience", { range, points: width, ...filter });
  const d = q.data;
  const yFormat = useCallback((v: number) => fmtNum(locale, v, 0), [locale]);
  const series: ChartSeries[] = useMemo(
    () => (d?.series ?? []).map((s, i) => ({ id: s.name, label: s.name, colorVar: seriesVar(i), points: s.points })),
    [d],
  );
  const bands: ChartBand[] = useMemo(
    () => wanBands(d?.wan ?? [], t),
    [d, t],
  );
  return (
    <Panel title={t("resilience.title")} meta={<>{t("resilience.meta")}{d && <>{" · "}<StepNote step={d.step} /></>}</>}>
      <div ref={ref}>
        {q.error ? (
          <ErrorState error={q.error} onRetry={q.reload} />
        ) : !d ? (
          <Skeleton height={220} />
        ) : (
          <>
            <h3 className="mb-2 font-medium text-ink">{t("resilience.queue_title")}</h3>
            <TimeChart
              series={series}
              xMin={d.start}
              xMax={d.end + d.step}
              height={220}
              yFormat={yFormat}
              yMin={0}
              bands={bands}
              ariaLabel={t("chart.aria", { title: t("resilience.queue_title"), count: fmtNum(locale, series.length, 0), range: rangeLabel(t, range) })}
            />
            <Legend
              label={t("chart.legend")}
              items={[
                ...series.map((s) => ({ key: s.id, label: s.label, swatch: swatches.line(s.colorVar, s.dash) })),
                ...(bands.length ? [{ key: "wan", label: t("field.wan_down_band"), swatch: swatches.wan() }] : []),
              ]}
            />
            {d.truncated && <p className="mt-2 text-sm text-ink-2">{t("resilience.truncated")}</p>}
            <h3 className="mb-2 mt-5 font-medium text-ink">{t("resilience.outages_title")}</h3>
            {d.outages.length === 0 ? (
              <EmptyState title={t("resilience.no_outages")} />
            ) : (
              <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
                <table className="w-full min-w-[620px] text-sm">
                  <caption className="sr-only">{t("resilience.outages_title")}</caption>
                  <thead>
                    <tr className="border-b border-line text-left text-ink-2">
                      <th scope="col" className="py-2 pr-3 font-medium">{t("resilience.node")}</th>
                      <th scope="col" className="py-2 pr-3 font-medium">{t("resilience.start")}</th>
                      <th scope="col" className="py-2 pr-3 text-right font-medium">{t("resilience.duration")}</th>
                      <th scope="col" className="py-2 pr-3 text-right font-medium">{archLabel(t, "edge")}</th>
                      <th scope="col" className="py-2 pr-3 text-right font-medium">{archLabel(t, "fog")}</th>
                      <th scope="col" className="py-2 text-right font-medium">{archLabel(t, "cloud")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.outages.map((o) => (
                      <tr key={o.start} className="border-b border-line last:border-0">
                        <th scope="row" className="py-2 pr-3 text-left font-medium"><Mono>{o.nodes.join(", ")}</Mono></th>
                        <td className="num py-2 pr-3">{fmtDateTime(locale, o.start)}</td>
                        <td className="num py-2 pr-3 text-right">
                          {fmtDuration(t, locale, o.duration_s)}
                          {o.end === null && <span className="block text-xs text-ink-2">{t("resilience.ongoing")}</span>}
                        </td>
                        {(["edge", "fog", "cloud"] as const).map((a) => (
                          <td key={a} className="num py-2 pr-3 text-right last:pr-0">
                            <span className={o.events[a] > 0 ? "font-semibold text-ink" : "text-muted"}>{fmtInt(locale, o.events[a] ?? 0)}</span>
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <h3 className="mb-2 mt-5 font-medium text-ink">{t("resilience.node_events_title")}</h3>
            {d.node_events.length === 0 ? (
              <EmptyState title={t("resilience.no_node_events")} />
            ) : (
              <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
                <table className="w-full min-w-[520px] text-sm">
                  <caption className="sr-only">{t("resilience.node_events_title")}</caption>
                  <thead>
                    <tr className="border-b border-line text-left text-ink-2">
                      <th scope="col" className="py-2 pr-3 font-medium">{t("events.time")}</th>
                      <th scope="col" className="py-2 pr-3 font-medium">{t("resilience.target")}</th>
                      <th scope="col" className="py-2 pr-3 font-medium">{t("events.event")}</th>
                      <th scope="col" className="py-2 font-medium">{t("resilience.reported_by")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.node_events.map((e) => (
                      <tr key={`${e.node}-${e.ts}-${e.event}-${e.target ?? ""}`} className="border-b border-line last:border-0">
                        <td className="num py-2 pr-3">{fmtDateTime(locale, e.ts)}</td>
                        <td className="py-2 pr-3"><Mono>{e.target ?? "–"}</Mono></td>
                        <td className="py-2 pr-3">
                          <StatusBadge status={e.event === "node_lost" ? "critical" : "good"} label={nodeEventLabel(t, e.event)} />
                        </td>
                        <td className="py-2"><Mono>{e.node}</Mono></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
    </Panel>
  );
}

function wanBands(wan: Wan[], t: T): ChartBand[] {
  const sorted = [...wan].sort((a, b) => a.start - b.start);
  const merged: { start: number; end: number | null; nodes: string[] }[] = [];
  for (const w of sorted) {
    const last = merged[merged.length - 1];
    const lastEnd = last ? (last.end ?? Infinity) : -Infinity;
    if (last && w.start <= lastEnd) {
      last.end = last.end === null || w.end === null ? null : Math.max(last.end, w.end);
      if (!last.nodes.includes(w.node)) last.nodes.push(w.node);
    } else {
      merged.push({ start: w.start, end: w.end, nodes: [w.node] });
    }
  }
  return merged.map((m) => ({ start: m.start, end: m.end, kind: "wan" as const, label: t("chart.wan_band", { node: m.nodes.join(", ") }) }));
}
