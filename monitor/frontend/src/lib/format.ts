import type { T } from "../i18n";

export const DASH = "—";

const cache = new Map<string, Intl.NumberFormat>();
function nf(locale: string, opts: Intl.NumberFormatOptions): Intl.NumberFormat {
  const key = locale + JSON.stringify(opts);
  let f = cache.get(key);
  if (!f) {
    f = new Intl.NumberFormat(locale, opts);
    cache.set(key, f);
  }
  return f;
}

export function fmtNum(locale: string, v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return DASH;
  return nf(locale, { maximumFractionDigits: digits, minimumFractionDigits: 0 }).format(v);
}

export function fmtFixed(locale: string, v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return DASH;
  return nf(locale, { maximumFractionDigits: digits, minimumFractionDigits: digits }).format(v);
}

export function fmtInt(locale: string, v: number | null | undefined): string {
  return fmtNum(locale, v, 0);
}

export function fmtPct(locale: string, v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return DASH;
  return nf(locale, { style: "percent", maximumFractionDigits: digits, minimumFractionDigits: digits }).format(v / 100);
}

export function fmtRate(locale: string, t: T, v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return DASH;
  const units = ["B", "kB", "MB", "GB"];
  let i = 0;
  let x = v;
  while (Math.abs(x) >= 1000 && i < units.length - 1) {
    x /= 1000;
    i++;
  }
  return t("units.per_second", { value: fmtNum(locale, x, x < 10 ? 2 : 1), unit: units[i] });
}

export function fmtBytes(locale: string, value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH;
  if (value >= 1e12) return `${fmtFixed(locale, value / 1e12, 1)} TB`;
  if (value >= 1e9) return `${fmtFixed(locale, value / 1e9, 1)} GB`;
  if (value >= 1e6) return `${fmtNum(locale, value / 1e6, 0)} MB`;
  return `${fmtNum(locale, value / 1e3, 0)} kB`;
}

export function fmtDuration(t: T, locale: string, seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return DASH;
  const s = Math.abs(seconds);
  if (s < 60 || (s < 600 && Math.round(s) % 60 !== 0)) return t("units.seconds_short", { value: fmtNum(locale, s, s < 10 ? 1 : 0) });
  if (s < 3600) return t("units.minutes_short", { value: fmtNum(locale, s / 60, s < 600 ? 1 : 0) });
  if (s < 86400) return t("units.hours_short", { value: fmtNum(locale, s / 3600, 1) });
  return t("units.days_short", { value: fmtNum(locale, s / 86400, 1) });
}

const dtCache = new Map<string, Intl.DateTimeFormat>();
function dtf(locale: string, opts: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = locale + JSON.stringify(opts);
  let f = dtCache.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat(locale, opts);
    dtCache.set(key, f);
  }
  return f;
}

export function fmtDateTime(locale: string, epochS: number | null | undefined, withSeconds = true): string {
  if (epochS === null || epochS === undefined) return DASH;
  return dtf(locale, {
    day: "2-digit", month: "2-digit", year: "numeric",
    hour: "2-digit", minute: "2-digit", second: withSeconds ? "2-digit" : undefined, hour12: false,
  }).format(new Date(epochS * 1000));
}

export function fmtTime(locale: string, epochS: number, withSeconds = true): string {
  return dtf(locale, { hour: "2-digit", minute: "2-digit", second: withSeconds ? "2-digit" : undefined, hour12: false })
    .format(new Date(epochS * 1000));
}

export function fmtDayMonth(locale: string, epochS: number): string {
  return dtf(locale, { day: "2-digit", month: "2-digit" }).format(new Date(epochS * 1000));
}

export function timeZoneLabel(): { name: string; offset: string } {
  const name = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const mins = -new Date().getTimezoneOffset();
  const sign = mins >= 0 ? "+" : "−";
  const abs = Math.abs(mins);
  const offset = `UTC${sign}${String(Math.floor(abs / 60)).padStart(2, "0")}:${String(abs % 60).padStart(2, "0")}`;
  return { name, offset };
}
