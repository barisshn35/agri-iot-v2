import { useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { useI18n } from "../i18n";
import { fmtDuration } from "../lib/format";
import { LineSwatch } from "./TimeChart";
import { Sep } from "./ui";

const MIN_CHART_WIDTH = 150;

export function fallbackWidth(): number {
  return Math.round(Math.min(Math.max(window.innerWidth - 80, 300), 1400) / 100) * 100;
}

export function useChartWidth(): [RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement | null>(null);
  const [w, setW] = useState(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => {
      if (el.clientWidth >= MIN_CHART_WIDTH) setW(Math.round(el.clientWidth / 100) * 100);
    };
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

export function StepNote({ step, rateWindow }: { step?: number; rateWindow?: number }) {
  const { t, locale } = useI18n();
  if (!step) return null;
  return (
    <span className="num">
      {t("chart.step", { step: fmtDuration(t, locale, step) })}
      {rateWindow ? <><Sep />{t("chart.rate_window", { window: fmtDuration(t, locale, rateWindow) })}</> : null}
    </span>
  );
}

export interface LegendItem {
  key: string;
  label: ReactNode;
  swatch: ReactNode;
}

export function Legend({ items, label }: { items: LegendItem[]; label: string }) {
  if (!items.length) return null;
  return (
    <ul aria-label={label} className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5 text-sm text-ink-2">
      {items.map((i) => (
        <li key={i.key} className="flex min-w-0 max-w-full items-center gap-1.5">
          {i.swatch}
          <span className="min-w-0 wrap-anywhere">{i.label}</span>
        </li>
      ))}
    </ul>
  );
}

export const swatches = {
  line: (colorVar: string, dash?: number[]) => <LineSwatch colorVar={colorVar} dash={dash} />,
  wan: () => (
    <span
      aria-hidden="true"
      className="swatch inline-block h-3 w-5 shrink-0 rounded-sm"
      style={{ background: "var(--band-wan)", borderTop: "3px solid var(--band-wan-line)" }}
    />
  ),
  tls: () => (
    <span aria-hidden="true" className="swatch inline-block h-3 w-5 shrink-0 rounded-sm" style={{ background: "var(--band-tls)" }} />
  ),
  lane: (colorVar = "--ink-2") => (
    <span aria-hidden="true" className="swatch inline-block h-1.5 w-5 shrink-0 rounded-sm" style={{ background: `var(${colorVar})` }} />
  ),
  threshold: () => (
    <svg width="22" height="10" aria-hidden="true" className="swatch shrink-0">
      <line x1="1" y1="5" x2="21" y2="5" stroke="var(--ink-2)" strokeWidth="1.5" strokeDasharray="6 4" />
    </svg>
  ),
  anomaly: () => (
    <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" className="swatch shrink-0">
      <path d="M7 1.5 12.5 7 7 12.5 1.5 7Z" fill="var(--surface)" stroke="var(--critical)" strokeWidth="2" />
    </svg>
  ),
};
