import { useCallback, useMemo, useState } from "react";
import { useI18n } from "../i18n";
import { modeLabel, phaseLabel, wanLabel } from "../lib/labels";
import { hashParam, screenshotMode } from "../lib/hashparams";
import { defaultView, resolveView, webglSupported, type NetworkView } from "../lib/webgl";
import { FallbackMap, Network3D } from "../components/Network3D";
import { prefs } from "../lib/prefs";
import { useApi } from "../lib/time";
import { layoutTransit } from "../lib/transit";
import { IndicativeBadge, RunStateNote, type RunCurrent } from "../components/RunParts";
import { ProgressBands } from "../components/RunProgress";
import { LayerLanes, StatusTable } from "../components/NetworkViews";
import { PhaseCalendar } from "../components/PhaseCalendar";
import { ServiceNotices, type StatusResp } from "../components/StatusParts";
import { TransitMap } from "../components/TransitMap";
import { EmptyState, ErrorState, Mono, Segmented, Skeleton } from "../components/ui";

type View = NetworkView;
const PLACEMENT_LINE: Record<string, string> = { edge: "bg-l-field", fog: "bg-l-wan-a", cloud: "bg-l-wan-b" };

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0 px-4 py-3">
      <dt className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{label}</dt>
      <dd className="mt-1 text-lg font-extrabold leading-tight text-ink wrap-anywhere">{children}</dd>
    </div>
  );
}

function Legend() {
  const { t } = useI18n();
  const items: [string, string, string][] = [
    ["field-net", "bg-l-field", ""], ["wan-a", "bg-l-wan-a", ""], ["wan-b", "bg-l-wan-b", ""],
    ["WireGuard", "bg-l-wg", ""], ["mgmt-net", "bg-l-mgmt", ""],
  ];
  return (
    <ul className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-2" aria-label={t("network.legend")}>
      {items.map(([name, cls]) => (
        <li key={name} className="flex items-center gap-1.5">
          <span aria-hidden="true" className={`swatch inline-block h-1.5 w-5 rounded-full ${cls}`} />
          {name}
        </li>
      ))}
      <li className="flex items-center gap-1.5">
        <span aria-hidden="true" className="swatch inline-block h-2.5 w-5 rounded-full bg-ink" />
        {t("network.in_service")}
      </li>
    </ul>
  );
}

export function OverviewView() {
  const { t } = useI18n();
  const q = useApi<StatusResp>("/api/status");
  const run = useApi<RunCurrent>("/api/run/current");
  const [view, setView] = useState<View>(() => resolveView(hashParam("view") ?? prefs.get("overview_view") ?? defaultView(), webglSupported()));
  const [fallback, setFallback] = useState(false);
  const fallBack = useCallback(() => setFallback(true), []);
  const d = q.data;
  const layout = useMemo(
    () => (d ? layoutTransit({ topology: d.topology, vms: d.vms, mode: d.mode, placement: d.placement, wanState: d.run.wan_state }) : null),
    [d],
  );
  const choose = (v: View) => {
    setView(v);
    prefs.set("overview_view", v);
  };
  const wan = d?.run.wan_state === "up" || d?.run.wan_state === "down" ? d.run.wan_state : null;

  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (!d || !layout) return <Skeleton lines={8} />;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <IndicativeBadge />
        {d.run.run_id && (
          <p className="text-sm text-ink-2">
            {t("overview.run")} <Mono>{d.run.run_id}</Mono>
            {d.run.total ? <span className="num ml-3">{t("overview.campaign_progress", { done: d.run.done ?? 0, total: d.run.total })}</span> : null}
          </p>
        )}
      </div>
      <RunStateNote current={run.data} />
      {run.data && <ProgressBands current={run.data} now={run.data.ts ?? 0} />}
      <dl className="grid grid-cols-2 divide-line overflow-hidden rounded-xl border border-line bg-surface sm:grid-cols-3 lg:grid-cols-5 lg:divide-x">
        <Fact label={t("status.mode")}>{modeLabel(t, d.mode)}</Fact>
        <Fact label={t("overview.phase")}>{phaseLabel(t, d.phase)}</Fact>
        <Fact label={t("overview.placement")}>
          {d.placement ? (
            <span className="flex items-center gap-2">
              <span aria-hidden="true" className={`swatch inline-block h-2 w-6 rounded-full ${PLACEMENT_LINE[d.placement] ?? "bg-ink"}`} />
              {d.placement}
            </span>
          ) : "—"}
        </Fact>
        <Fact label={t("overview.profile")}>{d.run.profile ?? "—"}</Fact>
        <Fact label={t("overview.wan")}>{wan ? wanLabel(t, wan) : "—"}</Fact>
      </dl>
      <PhaseCalendar phase={d.phase} outageS={d.run.condition?.outage_s ?? null} startedAt={d.run.phase_started_at}
        endsAt={d.run.phase_ends_at} now={d.ts} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
        <section aria-labelledby="network-title" className="min-w-0 rounded-xl border border-line bg-surface">
          <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
            <h2 id="network-title" className="font-semibold text-ink">{t("network.title")}</h2>
            <Segmented label={t("network.view")} hideLabel value={view} onChange={choose}
              options={[
                { value: "map", label: t("network.view_map") },
                { value: "layers", label: t("network.view_layers") },
                { value: "3d", label: t("network.view_3d") },
                { value: "table", label: t("network.view_table") },
              ]} />
          </header>
          <div className="p-4">
            {!d.available && <div className="mb-4"><EmptyState title={t("errors.prometheus_unavailable")} /></div>}
            {view === "map" && <TransitMap layout={layout} caption={t("network.map_caption")} />}
            {view === "layers" && <LayerLanes data={d} />}
            {view === "3d" && (fallback ? <FallbackMap data={d} /> : <Network3D data={d} still={screenshotMode()} onFallback={fallBack} />)}
            {view === "table" && <StatusTable data={d} />}
          </div>
          {view === "map" && <footer className="border-t border-line px-4 py-3"><Legend /></footer>}
        </section>
        <ServiceNotices data={d} />
      </div>
    </div>
  );
}
