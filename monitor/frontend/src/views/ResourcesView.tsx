import { useState, type ReactNode } from "react";
import { useI18n } from "../i18n";
import { DASH, show } from "../lib/fieldfmt";
import { fmtDuration, fmtNum, fmtPct, fmtRate } from "../lib/format";
import { prefs } from "../lib/prefs";
import { bytes, levelOf, sortServers, sparkline, type Level, type Server } from "../lib/resources";
import { useApi } from "../lib/time";
import { HealthBadge } from "../components/StatusParts";
import { EmptyState, ErrorState, Mono, Segmented, Skeleton, StatusBadge, SCROLL_FOCUS, meterProps, scrollable, Sep } from "../components/ui";

interface ResourcesResp { available: boolean; servers: Server[]; ts: number }

const LAYER_LINE: Record<string, string> = {
  field: "bg-l-field", edge: "bg-l-field", fog: "bg-l-wan-a", wan: "bg-l-wan-a", cloud: "bg-l-wan-b", mgmt: "bg-l-mgmt",
};
const LAYER_KEY: Record<string, string> = {
  field: "layer.field", edge: "layer.edge", fog: "layer.fog", wan: "layer.wan", cloud: "layer.cloud", mgmt: "layer.mgmt",
};
const METRIC_KEY: Record<string, string> = {
  cpu: "resources.cpu", ram_pct: "resources.ram", disk_pct: "resources.disk", steal: "resources.steal", offset_ms: "resources.offset",
};
const BAR: Record<Level, string> = { critical: "bg-critical", warning: "bg-warning", neutral: "bg-ink" };
const TEXT: Record<Level, string> = { critical: "text-critical", warning: "text-warning", neutral: "text-ink" };

function Bar({ value, level, label }: { value: number | null; level: Level; label: string }) {
  return (
    <div {...meterProps(value, label)} className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
      {value !== null && <div className={`h-full rounded-full ${BAR[level]}`} style={{ width: `${Math.min(100, Math.max(0, value))}%` }} />}
    </div>
  );
}

function Spark({ points, level }: { points: [number, number][]; level: Level }) {
  const line = sparkline(points, 120, 32);
  if (!line) return null;
  return (
    <svg viewBox="0 0 120 32" className="h-8 w-28" aria-hidden="true">
      <polyline points={line} fill="none" strokeWidth={2} strokeLinejoin="round"
        stroke={level === "critical" ? "var(--critical)" : level === "warning" ? "var(--warning)" : "var(--ink-2)"} />
    </svg>
  );
}

function Row({ label, value, level = "neutral", bar }: { label: string; value: string; level?: Level; bar?: ReactNode }) {
  return (
    <div className="grid grid-cols-[1fr_auto] items-baseline gap-x-3 gap-y-1.5 text-sm">
      <dt className="text-ink-2">{label}</dt>
      <dd className={`num font-semibold ${value === DASH ? "text-muted" : TEXT[level]}`}>{value}</dd>
      {bar && <dd className="col-span-2">{bar}</dd>}
    </div>
  );
}

function Card({ s }: { s: Server }) {
  const { t, locale } = useI18n();
  const cpu = levelOf(s, "cpu");
  const ram = levelOf(s, "ram_pct");
  const disk = levelOf(s, "disk_pct");
  const worst = s.flags.some((f) => f.level === "critical") || s.health === "down" ? "critical" : s.flags.length ? "warning" : null;
  return (
    <article aria-label={s.vm} className={`flex flex-col rounded-xl border bg-surface ${worst === "critical" ? "border-critical" : worst === "warning" ? "border-warning" : "border-line"}`}>
      <header className="flex items-start justify-between gap-2 border-b border-line px-4 py-3">
        <div className="min-w-0">
          <h2 className="text-lg font-extrabold text-ink"><Mono>{s.vm}</Mono></h2>
          <p className="flex items-center gap-1.5 text-xs text-muted">
            <span aria-hidden="true" className={`swatch inline-block h-1.5 w-4 rounded-full ${LAYER_LINE[s.layer] ?? "bg-l-mgmt"}`} />
            {t(LAYER_KEY[s.layer] ?? "layer.mgmt")}
          </p>
        </div>
        <HealthBadge health={s.health} />
      </header>
      <div className="flex items-end justify-between gap-3 px-4 pt-3">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{t("resources.cpu")}</p>
          <p className={`num text-3xl font-extrabold leading-tight ${s.cpu === null ? "text-muted" : TEXT[cpu]}`}>{show(s.cpu, (v) => fmtPct(locale, v, 0))}</p>
        </div>
        <Spark points={s.history.cpu} level={cpu} />
      </div>
      <div className="px-4 pt-1"><Bar value={s.cpu} level={cpu} label={t("resources.cpu")} /></div>
      <dl className="flex flex-col gap-1.5 px-4 py-3">
        <Row label={t("resources.ram")} level={ram} value={s.ram_total === null ? DASH : `${bytes(locale, s.ram_used)} / ${bytes(locale, s.ram_total)}`}
          bar={<Bar value={s.ram_pct} level={ram} label={t("resources.ram")} />} />
        <Row label={t("resources.disk")} level={disk} value={s.disk_total === null ? DASH : `${bytes(locale, s.disk_used)} / ${bytes(locale, s.disk_total)}`}
          bar={<Bar value={s.disk_pct} level={disk} label={t("resources.disk")} />} />
        <Row label={t("resources.net")} value={s.net_rx === null && s.net_tx === null ? DASH : `↓ ${show(s.net_rx, (v) => fmtRate(locale, t, v))}  ↑ ${show(s.net_tx, (v) => fmtRate(locale, t, v))}`} />
        <Row label={t("resources.load")} value={s.load1 === null ? DASH : `${fmtNum(locale, s.load1, 2)} / ${s.cores ?? DASH}`} />
        <Row label={t("resources.steal")} level={levelOf(s, "steal")} value={show(s.steal, (v) => fmtPct(locale, v, 1))} />
        <Row label={t("resources.offset")} level={levelOf(s, "offset_ms")} value={show(s.offset_ms, (v) => t("units.ms", { value: fmtNum(locale, v, 2) }))} />
        <Row label={t("resources.uptime")} value={show(s.uptime_s, (v) => fmtDuration(t, locale, v))} />
      </dl>
      <footer className="mt-auto border-t border-line px-4 py-2.5 text-sm">
        <p className="text-ink-2">{t("resources.containers", { count: s.containers.count })}</p>
        {s.containers.top.length > 0 && (
          <ul className="mt-1 flex flex-col gap-0.5">
            {s.containers.top.map((c) => (
              <li key={c.name} className="flex justify-between gap-2"><Mono>{c.name}</Mono>
                <span className="num text-ink-2">{show(c.cpu_cores, (v) => fmtPct(locale, v * 100, 0))}<Sep />{bytes(locale, c.memory_bytes)}</span></li>
            ))}
          </ul>
        )}
        {s.flags.length > 0 && (
          <ul className="mt-2 flex flex-wrap gap-1.5">
            {s.flags.map((f) => <li key={f.metric}><StatusBadge status={f.level} label={t(METRIC_KEY[f.metric] ?? "resources.cpu")} /></li>)}
          </ul>
        )}
      </footer>
    </article>
  );
}

function List({ servers }: { servers: Server[] }) {
  const { t, locale } = useI18n();
  return (
    <div {...scrollable(t("a11y.scroll_table"))} className={`overflow-x-auto rounded-xl border border-line bg-surface ${SCROLL_FOCUS}`}>
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{t("resources.table_caption")}</caption>
        <thead>
          <tr className="border-b border-line-strong text-left text-xs uppercase tracking-[0.06em] text-ink-2">
            {["resources.server", "resources.health", "resources.cpu", "resources.ram", "resources.disk", "resources.load", "resources.steal", "resources.offset"].map((k) => (
              <th key={k} scope="col" className="px-3 py-2 font-semibold">{t(k)}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {servers.map((s) => (
            <tr key={s.vm} className="border-b border-line">
              <th scope="row" className="px-3 py-2 text-left font-normal"><Mono>{s.vm}</Mono></th>
              <td className="px-3 py-2"><HealthBadge health={s.health} /></td>
              <td className={`num px-3 py-2 font-semibold ${TEXT[levelOf(s, "cpu")]}`}>{show(s.cpu, (v) => fmtPct(locale, v, 0))}</td>
              <td className={`num px-3 py-2 font-semibold ${TEXT[levelOf(s, "ram_pct")]}`}>{show(s.ram_pct, (v) => fmtPct(locale, v, 0))}</td>
              <td className={`num px-3 py-2 font-semibold ${TEXT[levelOf(s, "disk_pct")]}`}>{show(s.disk_pct, (v) => fmtPct(locale, v, 0))}</td>
              <td className="num px-3 py-2">{s.load1 === null ? DASH : `${fmtNum(locale, s.load1, 2)} / ${s.cores ?? DASH}`}</td>
              <td className={`num px-3 py-2 ${TEXT[levelOf(s, "steal")]}`}>{show(s.steal, (v) => fmtPct(locale, v, 1))}</td>
              <td className={`num px-3 py-2 ${TEXT[levelOf(s, "offset_ms")]}`}>{show(s.offset_ms, (v) => t("units.ms", { value: fmtNum(locale, v, 2) }))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ResourcesView() {
  const { t } = useI18n();
  const q = useApi<ResourcesResp>("/api/resources");
  const [order, setOrder] = useState<"layer" | "worst">(() => (prefs.get("resources_order") === "worst" ? "worst" : "layer"));
  const [mode, setMode] = useState<"cards" | "list">(() => (prefs.get("resources_mode") === "list" ? "list" : "cards"));
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (!q.data) return <Skeleton lines={8} />;
  if (!q.data.available) return <EmptyState title={t("errors.prometheus_unavailable")} />;
  const servers = sortServers(q.data.servers, order);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-ink-2">{t("resources.intro")}</p>
        <div className="flex flex-wrap gap-3">
          <Segmented label={t("resources.order")} value={order} onChange={(v) => { setOrder(v); prefs.set("resources_order", v); }}
            options={[{ value: "layer", label: t("resources.by_layer") }, { value: "worst", label: t("resources.worst_first") }]} />
          <Segmented label={t("resources.mode")} hideLabel value={mode} onChange={(v) => { setMode(v); prefs.set("resources_mode", v); }}
            options={[{ value: "cards", label: t("resources.cards") }, { value: "list", label: t("resources.list") }]} />
        </div>
      </div>
      {mode === "cards" ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {servers.map((s) => <Card key={s.vm} s={s} />)}
        </div>
      ) : (
        <List servers={servers} />
      )}
    </div>
  );
}
