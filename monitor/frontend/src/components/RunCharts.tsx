import type { ReactNode } from "react";
import {
  Bar, BarChart, CartesianGrid, ErrorBar, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { useI18n } from "../i18n";
import { Legend } from "./ChartParts";
import { LineSwatch } from "./TimeChart";

export type Row = Record<string, number | string | null | number[]>;

export interface PlotSeries {
  key: string;
  label: string;
  color: string;
  dash?: string;
}
export interface PlotMarker {
  axis: "x" | "y";
  value: number | string;
  label: string;
  secondary?: boolean;
  colorVar?: string;
}
export interface PlotBand {
  from: number | string;
  to: number | string;
  label?: string;
}

interface PlotProps {
  kind: "line" | "bar";
  data: Row[];
  xKey: string;
  series: PlotSeries[];
  height?: number;
  ariaLabel: string;
  xFormat?: (value: number) => string;
  yFormat?: (value: number) => string;
  xNumeric?: boolean;
  xLog?: boolean;
  yLog?: boolean;
  domain?: [number, number];
  errorKey?: (series: PlotSeries) => string | undefined;
  markers?: PlotMarker[];
  bands?: PlotBand[];
  footer?: ReactNode;
  yUnit?: string;
}

const AXIS = { stroke: "var(--line-strong)", tick: { fill: "var(--ink-2)", fontSize: 12 } };

const BADGE_HEIGHT = 16;
const BADGE_ROW = BADGE_HEIGHT + 3;
const BADGE_GAP = 3;
const PLOT_GAP = BADGE_HEIGHT / 2 + 4;
const MARGIN = 12;
const PRIMARY_DASH = [6, 4];
const SECONDARY_DASH = [2, 4];

interface MarkerGroup {
  axis: "x" | "y";
  value: number | string;
  items: PlotMarker[];
  first: number;
  text: string;
  width: number;
  offset: number;
}

function markerDash(marker: PlotMarker): number[] {
  return marker.secondary ? SECONDARY_DASH : PRIMARY_DASH;
}

function sortGroups(groups: MarkerGroup[], direction: 1 | -1): MarkerGroup[] {
  if (groups.some((group) => typeof group.value !== "number")) return groups;
  return [...groups].sort((a, b) => direction * (Number(a.value) - Number(b.value)));
}

function groupMarkers(markers: PlotMarker[]): MarkerGroup[] {
  const groups = new Map<string, MarkerGroup>();
  for (const marker of markers) {
    const key = `${marker.axis}:${marker.value}`;
    const group = groups.get(key) ?? { axis: marker.axis, value: marker.value, items: [], first: 0, text: "", width: 0, offset: 0 };
    group.items.push(marker);
    groups.set(key, group);
  }
  const all = Array.from(groups.values());
  const xs = sortGroups(all.filter((group) => group.axis === "x"), 1);
  const ys = sortGroups(all.filter((group) => group.axis === "y"), -1);
  const ordered = [...xs, ...ys];
  let next = 1;
  for (const group of ordered) {
    group.first = next;
    next += group.items.length;
    group.text = group.items.length > 1 ? `${group.first}–${next - 1}` : String(group.first);
    group.width = group.text.length * 6.6 + 8;
  }
  xs.forEach((group, row) => {
    group.offset = BADGE_HEIGHT / 2 + 2 + row * BADGE_ROW;
  });
  let used = BADGE_GAP;
  for (const group of [...ys].reverse()) {
    group.offset = used + group.width / 2;
    used += group.width + BADGE_GAP;
  }
  return ordered;
}

function markerMargins(groups: MarkerGroup[]): { top: number; right: number } {
  const xs = groups.filter((group) => group.axis === "x");
  const ys = groups.filter((group) => group.axis === "y");
  const top = xs.length ? xs.length * BADGE_ROW + PLOT_GAP : MARGIN;
  const halfX = Math.max(0, ...xs.map((group) => group.width / 2 + 2));
  const rightY = ys.length ? ys.reduce((sum, group) => sum + group.width + BADGE_GAP, BADGE_GAP) : 0;
  return { top, right: Math.max(MARGIN, halfX, rightY) };
}

function MarkerLine({ x1, y1, x2, y2, group }: { x1: number; y1: number; x2: number; y2: number; group: MarkerGroup }) {
  const vertical = group.axis === "x";
  const start = vertical ? Math.min(y1, y2) : Math.min(x1, x2);
  const end = vertical ? Math.max(y1, y2) : Math.max(x1, x2);
  const step = (end - start) / group.items.length;
  const badgeX = vertical ? x1 : end + group.offset;
  const badgeY = vertical ? group.offset : y1;
  return (
    <g>
      <line x1={vertical ? x1 : end} y1={vertical ? badgeY : y1} x2={vertical ? x1 : badgeX} y2={vertical ? start : y1} stroke="var(--line-strong)" />
      {group.items.map((marker, i) => (
        <line
          key={i}
          x1={vertical ? x1 : start + i * step}
          y1={vertical ? start + i * step : y1}
          x2={vertical ? x1 : start + (i + 1) * step}
          y2={vertical ? start + (i + 1) * step : y1}
          stroke={`var(${marker.colorVar ?? "--critical"})`}
          strokeWidth={1.5}
          strokeDasharray={markerDash(marker).join(" ")}
        />
      ))}
      <rect x={badgeX - group.width / 2} y={badgeY - BADGE_HEIGHT / 2} width={group.width} height={BADGE_HEIGHT} rx={4} fill="var(--surface)" stroke="var(--line-strong)" />
      <text x={badgeX} y={badgeY} fill="var(--ink)" fontSize={11} style={{ fontFamily: "var(--font-mono)" }} textAnchor="middle" dominantBaseline="central">{group.text}</text>
    </g>
  );
}

export function MarkerLegend({ markers }: { markers: PlotMarker[] }) {
  const { t } = useI18n();
  const items = groupMarkers(markers).flatMap((group) => group.items.map((marker, i) => ({
    key: `${group.axis}-${group.value}-${i}`,
    label: marker.label,
    swatch: (
      <span className="flex shrink-0 items-center gap-1.5">
        <span className="num font-mono text-xs text-ink">{group.first + i}</span>
        <LineSwatch colorVar={marker.colorVar ?? "--critical"} dash={markerDash(marker)} />
      </span>
    ),
  })));
  return <Legend label={t("chart.legend")} items={items} />;
}

function errorBar(key: string | undefined, stroke: string) {
  return key ? <ErrorBar dataKey={key} stroke={stroke} width={6} /> : null;
}

export function Plot(p: PlotProps) {
  const numeric = p.xNumeric ?? false;
  const groups = groupMarkers(p.markers ?? []);
  const margins = markerMargins(groups);
  const margin = { top: margins.top, right: margins.right, bottom: 4, left: 0 };
  const tooltipStyle = { background: "var(--surface)", border: "1px solid var(--line-strong)", color: "var(--ink)", borderRadius: 8, fontSize: 14 };
  const xAxis = (
    <XAxis
      dataKey={p.xKey}
      type={numeric ? "number" : "category"}
      domain={numeric ? p.domain ?? ["dataMin", "dataMax"] : undefined}
      scale={p.xLog ? "log" : "auto"}
      tickFormatter={p.xFormat ? (value) => p.xFormat?.(Number(value)) ?? "" : undefined}
      {...AXIS}
      minTickGap={24}
    />
  );
  const yAxis = (
    <YAxis
      {...AXIS}
      width={76}
      scale={p.yLog ? "log" : "auto"}
      domain={p.yLog ? ["auto", "auto"] : [0, "auto"]}
      tickFormatter={p.yFormat ? (value) => p.yFormat?.(Number(value)) ?? "" : undefined}
    />
  );
  const overlays = [
    ...(p.bands ?? []).map((band, i) => (
      <ReferenceArea key={`band-${i}`} x1={band.from} x2={band.to} fill="var(--band-wan)" stroke="var(--band-wan-line)" ifOverflow="hidden" label={band.label ? { value: band.label, fill: "var(--ink)", fontSize: 12, position: "insideTop" } : undefined} />
    )),
    ...groups.map((group) => (
      <ReferenceLine
        key={`marker-${group.axis}-${group.value}`}
        {...(group.axis === "x" ? { x: group.value } : { y: group.value })}
        ifOverflow="extendDomain"
        shape={(line: { x1: number; y1: number; x2: number; y2: number }) => <MarkerLine x1={line.x1} y1={line.y1} x2={line.x2} y2={line.y2} group={group} />}
      />
    )),
  ];
  const tooltip = (
    <Tooltip
      contentStyle={tooltipStyle}
      labelFormatter={p.xFormat ? (value) => p.xFormat?.(Number(value)) ?? "" : undefined}
      formatter={p.yFormat ? (value) => p.yFormat?.(Number(value)) ?? "" : undefined}
    />
  );
  const grid = <CartesianGrid stroke="var(--line)" strokeDasharray="3 3" />;
  return (
    <div role="img" aria-label={p.ariaLabel} style={{ width: "100%", height: (p.height ?? 240) + margins.top - MARGIN }}>
      <ResponsiveContainer width="100%" height="100%">
        {p.kind === "bar" ? (
          <BarChart data={p.data} margin={margin}>
            {grid}{xAxis}{yAxis}{tooltip}{overlays}
            {p.series.map((s) => (
              <Bar key={s.key} dataKey={s.key} name={s.label} fill={s.color} isAnimationActive={false}>
                {errorBar(p.errorKey?.(s), "var(--ink)")}
              </Bar>
            ))}
          </BarChart>
        ) : (
          <LineChart data={p.data} margin={margin}>
            {grid}{xAxis}{yAxis}{tooltip}{overlays}
            {p.series.map((s) => (
              <Line key={s.key} dataKey={s.key} name={s.label} stroke={s.color} strokeWidth={2} strokeDasharray={s.dash} dot={false} connectNulls={false} isAnimationActive={false}>
                {errorBar(p.errorKey?.(s), s.color)}
              </Line>
            ))}
          </LineChart>
        )}
      </ResponsiveContainer>
    </div>
  );
}
