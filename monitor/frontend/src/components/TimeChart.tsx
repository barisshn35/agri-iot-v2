import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import uPlot from "uplot";
import { useI18n } from "../i18n";
import { fmtDateTime, fmtDayMonth, fmtTime } from "../lib/format";
import { cssVar, useTheme } from "../lib/theme";

export type Point = [number, number | null];

export interface ChartSeries {
  id: string;
  label: string;
  colorVar: string;
  dash?: number[];
  points: Point[];
}
export interface ChartBand {
  start: number;
  end: number | null;
  kind: "wan" | "tls";
  label: string;
}
export interface ChartLane {
  start: number;
  end: number | null;
  colorVar: string;
  lane: number;
  label: string;
}
export interface ChartMarker {
  t: number;
  v: number;
  label: string;
}

interface Props {
  series: ChartSeries[];
  xMin: number;
  xMax: number;
  height?: number;
  yFormat: (v: number) => string;
  thresholds?: number[];
  bands?: ChartBand[];
  lanes?: ChartLane[];
  markers?: ChartMarker[];
  ariaLabel: string;
  yMin?: number;
  yMax?: number;
}

function diamond(ctx: CanvasRenderingContext2D, x: number, y: number, r: number) {
  ctx.beginPath();
  ctx.moveTo(x, y - r);
  ctx.lineTo(x + r, y);
  ctx.lineTo(x, y + r);
  ctx.lineTo(x - r, y);
  ctx.closePath();
}

export function useFontsReady(): boolean {
  const fonts = typeof document === "undefined" ? undefined : document.fonts;
  const [ready, setReady] = useState(() => !fonts || fonts.status === "loaded");
  useEffect(() => {
    if (ready || !fonts) return;
    let live = true;
    fonts.ready.then(() => { if (live) setReady(true); });
    return () => { live = false; };
  }, [ready, fonts]);
  return ready;
}

export function TimeChart(p: Props) {
  const { locale, t } = useI18n();
  const { version } = useTheme();
  const wrap = useRef<HTMLDivElement>(null);
  const plotRef = useRef<uPlot | null>(null);
  const latestProps = useRef(p);
  latestProps.current = p;
  const [hover, setHover] = useState<{ idx: number; left: number; top: number } | null>(null);
  const height = p.height ?? 260;

  const data = useMemo(() => {
    const xsSet = new Set<number>();
    for (const s of p.series) for (const [x] of s.points) xsSet.add(x);
    for (const m of p.markers ?? []) xsSet.add(m.t);
    const xs = Array.from(xsSet).sort((a, b) => a - b);
    const index = new Map(xs.map((x, i) => [x, i]));
    const ys = p.series.map((s) => {
      const arr: (number | null | undefined)[] = new Array(xs.length).fill(undefined);
      for (const [x, v] of s.points) arr[index.get(x)!] = v;

      for (let i = 0; i < arr.length; i++) {
        if (arr[i] !== null) continue;
        for (let j = i - 1; j >= 0 && arr[j] === undefined; j--) arr[j] = null;
        let j = i + 1;
        for (; j < arr.length && arr[j] === undefined; j++) arr[j] = null;
        i = j - 1;
      }
      return arr;
    });
    return [xs, ...ys] as uPlot.AlignedData;
  }, [p.series, p.markers]);

  const hasData = p.series.some((s) => s.points.some(([, v]) => v !== null));
  const fontsReady = useFontsReady();

  useEffect(() => {
    const p = latestProps.current;
    const el = wrap.current;
    if (!el || !hasData) return;
    const dpr = window.devicePixelRatio || 1;
    const axisColor = cssVar("--chart-axis");
    const gridColor = cssVar("--chart-grid");
    const inkColor = cssVar("--ink-2");
    const span = p.xMax - p.xMin;
    const font = `12px ${getComputedStyle(document.body).fontFamily}`;

    const xValues = (_u: uPlot, splits: number[]) =>
      splits.map((v) =>
        span <= 2 * 86400 ? fmtTime(locale, v, span <= 600) : span <= 7 * 86400 ? `${fmtDayMonth(locale, v)} ${fmtTime(locale, v, false)}` : fmtDayMonth(locale, v),
      );
    const xSpace = span <= 2 * 86400 ? 70 : span <= 7 * 86400 ? 110 : 80;

    const drawBands = (u: uPlot) => {
      const ctx = u.ctx;
      const { left, top, width, height: h } = u.bbox;
      ctx.save();
      ctx.beginPath();
      ctx.rect(left, top, width, h);
      ctx.clip();
      for (const b of p.bands ?? []) {
        const x0 = u.valToPos(b.start, "x", true);
        const x1 = u.valToPos(b.end ?? p.xMax, "x", true);
        if (x1 < left || x0 > left + width) continue;
        ctx.fillStyle = cssVar(b.kind === "wan" ? "--band-wan" : "--band-tls");
        ctx.fillRect(x0, top, Math.max(x1 - x0, 2 * dpr), h);
        if (b.kind === "wan") {
          ctx.fillStyle = cssVar("--band-wan-line");
          ctx.fillRect(x0, top, Math.max(x1 - x0, 2 * dpr), 3 * dpr);
          if (x1 - x0 > 60 * dpr) {
            ctx.fillStyle = inkColor;
            ctx.font = `${12 * dpr}px ${getComputedStyle(document.body).fontFamily}`;
            ctx.textBaseline = "top";
            ctx.fillText(b.label, Math.max(x0, left) + 4 * dpr, top + 6 * dpr, x1 - x0 - 8 * dpr);
          }
        }
      }

      for (const l of p.lanes ?? []) {
        const x0 = u.valToPos(l.start, "x", true);
        const x1 = u.valToPos(l.end ?? p.xMax, "x", true);
        const y = top + h - (l.lane + 1) * 7 * dpr;
        ctx.fillStyle = cssVar(l.colorVar);
        ctx.fillRect(x0, y, Math.max(x1 - x0, 3 * dpr), 5 * dpr);
      }
      ctx.restore();
    };

    const drawOverlay = (u: uPlot) => {
      const ctx = u.ctx;
      const { left, top, width, height: h } = u.bbox;
      ctx.save();
      ctx.beginPath();
      ctx.rect(left, top, width, h);
      ctx.clip();
      for (const value of p.thresholds ?? []) {
        const y = u.valToPos(value, "y", true);
        ctx.strokeStyle = inkColor;
        ctx.lineWidth = 1.5 * dpr;
        ctx.setLineDash([6 * dpr, 4 * dpr]);
        ctx.beginPath();
        ctx.moveTo(left, y);
        ctx.lineTo(left + width, y);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      for (const m of p.markers ?? []) {
        const x = u.valToPos(m.t, "x", true);
        const y = u.valToPos(m.v, "y", true);
        diamond(ctx, x, y, 6 * dpr);
        ctx.fillStyle = cssVar("--surface");
        ctx.fill();
        ctx.lineWidth = 2.5 * dpr;
        ctx.strokeStyle = cssVar("--critical");
        ctx.stroke();
      }
      ctx.restore();
    };

    const opts: uPlot.Options = {
      width: Math.max(el.clientWidth, 200),
      height,
      pxAlign: 0,
      legend: { show: false },
      cursor: {
        drag: { x: false, y: false },
        points: { size: 8, width: 2 },
        focus: { prox: 24 },
      },
      focus: { alpha: 0.35 },
      scales: {
        x: { time: true, range: () => [p.xMin, p.xMax] },
        y: {
          range: (_u, dmin, dmax) => {
            let lo = dmin ?? 0;
            let hi = dmax ?? 1;
            for (const value of p.thresholds ?? []) {
              lo = Math.min(lo, value);
              hi = Math.max(hi, value);
            }
            if (p.yMin !== undefined) lo = Math.min(lo, p.yMin);
            if (p.yMax !== undefined) hi = Math.max(hi, p.yMax);
            if (hi - lo < 1e-9) {
              hi += 1;
              lo -= 1;
            }
            const pad = (hi - lo) * 0.08;

            const lanePx = p.lanes?.length ? (Math.max(...p.lanes.map((l) => l.lane)) + 1) * 7 + 6 : 0;
            const laneUnits = ((hi - lo + 2 * pad) * lanePx) / Math.max(height - 40, 80);
            return [lo - pad - laneUnits, hi + pad];
          },
        },
      },
      axes: [
        {
          stroke: axisColor,
          grid: { stroke: gridColor, width: 1 },
          ticks: { stroke: gridColor, width: 1, size: 4 },
          font,
          values: xValues,
          space: xSpace,
        },
        {
          stroke: axisColor,
          grid: { stroke: gridColor, width: 1 },
          ticks: { show: false },
          font,
          size: (u, values) => {
            if (!values) return 48;
            const ctx = u.ctx;
            ctx.font = `${12 * dpr}px ${getComputedStyle(document.body).fontFamily}`;
            return Math.ceil(Math.max(...values.map((v) => ctx.measureText(v).width)) / dpr) + 16;
          },

          filter: (_u, splits) => splits.map((v) => (p.yMin !== undefined && v < p.yMin - 1e-9 ? null : v)),
          values: (_u, splits) => splits.map((v) => (v === null || v === undefined ? "" : p.yFormat(v))),
        },
      ],
      series: [
        {},
        ...p.series.map((s) => ({
          label: s.label,
          stroke: cssVar(s.colorVar),
          width: 2,
          dash: s.dash && s.dash.length ? s.dash : undefined,
          spanGaps: false,
          points: { size: 5, width: 1.5, fill: cssVar("--surface") },
        })),
      ],
      hooks: {
        drawAxes: [drawBands],
        draw: [drawOverlay],
        setCursor: [
          (u) => {
            const idx = u.cursor.idx;
            if (idx === null || idx === undefined || u.cursor.left === undefined || u.cursor.left < 0) {
              setHover(null);
            } else {
              setHover({ idx, left: u.cursor.left, top: u.cursor.top ?? 0 });
            }
          },
        ],
      },
    };
    const plot = new uPlot(opts, data, el);
    plotRef.current = plot;
    const ro = new ResizeObserver(() => {
      const w = Math.max(el.clientWidth, 200);
      if (Math.abs(w - plot.width) > 1) plot.setSize({ width: w, height });
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      plot.destroy();
      plotRef.current = null;
      setHover(null);
    };
  }, [data, hasData, fontsReady, version, locale, height, p.xMin, p.xMax, p.bands, p.lanes, p.markers, p.thresholds, p.series, p.yFormat, p.yMin, p.yMax]);

  if (!hasData) {
    return (
      <div
        className="flex items-center justify-center rounded-lg bg-surface-2 px-4 text-center text-sm text-ink-2"
        style={{ height }}
        role="status"
      >
        {t("state.no_data_range")}
      </div>
    );
  }

  const xs = data[0] as number[];
  const hx = hover ? xs[hover.idx] : null;
  const rows =
    hover && hx !== null
      ? p.series
          .map((s, i) => ({ s, v: (data[i + 1] as (number | null | undefined)[])[hover.idx] }))
          .filter((r) => r.v !== undefined)
      : [];
  const anomaliesHere = hover && hx !== null ? (p.markers ?? []).filter((m) => m.t === hx) : [];
  const plotW = plotRef.current?.width ?? 0;
  const dpr = typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1;
  const cursorX = hover ? hover.left + (plotRef.current?.bbox.left ?? 0) / dpr : 0;
  const tipStyle: CSSProperties =
    cursorX > plotW / 2 ? { top: 8, right: plotW - cursorX + 14 } : { top: 8, left: cursorX + 14 };

  return (
    <div className="relative" role="img" aria-label={p.ariaLabel}>
      <div ref={wrap} className="w-full" style={{ minHeight: height }} />
      {hover && hx !== null && (rows.length > 0 || anomaliesHere.length > 0) && (
        <div
          className="pointer-events-none absolute z-10 max-w-[260px] rounded-md border border-line bg-surface px-3 py-2 text-xs text-ink"
          style={tipStyle}
        >
          <div className="mb-1 num">{fmtDateTime(locale, hx)}</div>
          {rows.map(({ s, v }) => (
            <div key={s.id} className="flex items-center gap-2">
              <span className="swatch inline-block h-0.5 w-3 shrink-0" style={{ background: `var(${s.colorVar})` }} />
              <span className="min-w-0 flex-1 truncate">{s.label}</span>
              <span className="num">{v === null ? t("chart.gap") : p.yFormat(v as number)}</span>
            </div>
          ))}
          {anomaliesHere.map((m, i) => (
            <div key={i} className="mt-1 text-ink-2">{m.label}</div>
          ))}
        </div>
      )}
    </div>
  );
}

export function LineSwatch({ colorVar, dash }: { colorVar: string; dash?: number[] }) {
  return (
    <svg width="22" height="10" aria-hidden="true" className="swatch shrink-0">
      <line
        x1="1" y1="5" x2="21" y2="5"
        stroke={`var(${colorVar})`}
        strokeWidth="2.5"
        strokeDasharray={dash && dash.length ? dash.join(" ") : undefined}
        strokeLinecap="round"
      />
    </svg>
  );
}
