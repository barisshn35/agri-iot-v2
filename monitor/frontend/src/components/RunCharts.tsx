import type { ReactNode } from "react";
import {
  Bar, BarChart, CartesianGrid, ErrorBar, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";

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

function errorBar(key: string | undefined, stroke: string) {
  return key ? <ErrorBar dataKey={key} stroke={stroke} width={6} /> : null;
}

export function Plot(p: PlotProps) {
  const numeric = p.xNumeric ?? false;
  const tooltipStyle = { background: "var(--surface)", border: "1px solid var(--line-strong)", color: "var(--ink)", borderRadius: 8, fontSize: 13 };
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
      width={64}
      scale={p.yLog ? "log" : "auto"}
      domain={p.yLog ? ["auto", "auto"] : [0, "auto"]}
      tickFormatter={p.yFormat ? (value) => p.yFormat?.(Number(value)) ?? "" : undefined}
    />
  );
  const overlays = [
    ...(p.bands ?? []).map((band, i) => (
      <ReferenceArea key={`band-${i}`} x1={band.from} x2={band.to} fill="var(--band-wan)" stroke="var(--band-wan-line)" ifOverflow="hidden" label={band.label ? { value: band.label, fill: "var(--ink)", fontSize: 12, position: "insideTop" } : undefined} />
    )),
    ...(p.markers ?? []).map((marker, i) => (
      <ReferenceLine
        key={`marker-${i}`}
        {...(marker.axis === "x" ? { x: marker.value } : { y: marker.value })}
        stroke="var(--critical)"
        strokeDasharray={marker.secondary ? "2 4" : "6 4"}
        label={{ value: marker.label, fill: "var(--ink)", fontSize: 12, position: "insideTopRight" }}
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
    <div role="img" aria-label={p.ariaLabel} style={{ width: "100%", height: p.height ?? 240 }}>
      <ResponsiveContainer width="100%" height="100%">
        {p.kind === "bar" ? (
          <BarChart data={p.data} margin={{ top: 12, right: 12, bottom: 4, left: 0 }}>
            {grid}{xAxis}{yAxis}{tooltip}{overlays}
            {p.series.map((s) => (
              <Bar key={s.key} dataKey={s.key} name={s.label} fill={s.color} isAnimationActive={false}>
                {errorBar(p.errorKey?.(s), "var(--ink)")}
              </Bar>
            ))}
          </BarChart>
        ) : (
          <LineChart data={p.data} margin={{ top: 12, right: 12, bottom: 4, left: 0 }}>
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
