import { useI18n } from "../i18n";
import { modeLabel, phaseLabel, wanLabel } from "../lib/labels";
import { useApi } from "../lib/time";
import { IndicativeNote, RunStateNote, type RunCurrent } from "../components/RunParts";
import { HealthBadge, ServiceChip, StatusBand, type StatusResp, type VmRow } from "../components/StatusParts";
import { EmptyState, ErrorState, Icon, Mono, Panel, Skeleton, type IconName } from "../components/ui";

function NodeCard({ row, icon }: { row: VmRow; icon: IconName }) {
  const shown = row.services.filter((s) => s.job !== "cadvisor" || s.state !== "standby");
  return (
    <div className="min-w-0 rounded-lg border border-line bg-surface-2 px-3 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex min-w-0 items-center gap-2 font-medium text-ink">
          <Icon name={icon} size={16} className="shrink-0 text-ink-2" />
          <Mono>{row.vm}</Mono>
        </span>
        <HealthBadge health={row.health} />
      </div>
      {shown.length > 0 && (
        <ul className="mt-2 flex flex-wrap gap-1.5">
          {shown.map((service) => (
            <li key={service.job}><ServiceChip service={service} /></li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Link({ label, state }: { label: string; state?: "down" | "up" | null }) {
  const color = state === "down" ? "text-critical" : "text-ink-2";
  return (
    <div className={`flex min-w-16 flex-col items-center justify-center text-center text-xs ${color}`} aria-hidden="true">
      <span className="wrap-anywhere">{label}</span>
      <span className="hidden text-lg leading-none md:block">→</span>
      <span className="text-lg leading-none md:hidden">↓</span>
    </div>
  );
}

function Column({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-1 flex-col gap-2">
      <h3 className="text-sm text-ink-2">{title}</h3>
      {children}
    </div>
  );
}

export function OverviewView() {
  const { t } = useI18n();
  const q = useApi<StatusResp>("/api/status");
  const run = useApi<RunCurrent>("/api/run/current");
  const d = q.data;
  const byRole = (role: string) => (d?.vms ?? []).filter((n) => n.role === role);
  const card = (row: VmRow) => <NodeCard key={row.vm} row={row} icon={row.role === "hub" ? "leaf" : "server"} />;
  const wanState = d?.run.wan_state;
  const wan = wanState === "up" || wanState === "down" ? wanState : null;

  return (
    <div className="space-y-5">
      <StatusBand data={d} />
      <RunStateNote current={run.data} />
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !d ? (
        <Skeleton lines={6} />
      ) : (
        <Panel title={t("overview.topology_title")} meta={<IndicativeNote />}>
          <dl className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-5">
            <Fact label={t("status.mode")} value={modeLabel(t, d.mode)} />
            <Fact label={t("overview.phase")} value={phaseLabel(t, d.phase)} />
            <Fact label={t("overview.placement")} value={d.placement ?? "–"} mono />
            <Fact label={t("overview.profile")} value={d.run.profile ?? "–"} mono />
            <Fact label={t("overview.wan")} value={wan ? wanLabel(t, wan) : "–"} />
          </dl>
          {!d.available && <div className="mb-4"><EmptyState title={t("errors.prometheus_unavailable")} /></div>}
          <div className="flex flex-col gap-3 md:flex-row md:items-stretch">
            <Column title={t("overview.edge")}>{byRole("edge").map(card)}</Column>
            <Link label={t("overview.field_net")} />
            <Column title={t("overview.fog")}>{byRole("fog").map(card)}</Column>
            <Link label={t("overview.wan_a")} state={wan} />
            <Column title={t("overview.router")}>{byRole("router").map(card)}</Column>
            <Link label={t("overview.wan_b")} state={wan} />
            <Column title={t("overview.cloud")}>{byRole("cloud").map(card)}</Column>
          </div>
          <div className="mt-4 grid gap-3 border-t border-line pt-4 sm:grid-cols-3">
            <Column title={t("overview.monitoring")}>{byRole("monitoring").map(card)}</Column>
            <Column title={t("overview.access")}>{byRole("access").map(card)}</Column>
            <Column title={t("overview.hub")}>{byRole("hub").map(card)}</Column>
          </div>
        </Panel>
      )}
    </div>
  );
}

function Fact({ label, value, mono = false }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="rounded-lg bg-surface-2 p-3">
      <dt className="text-sm text-ink-2">{label}</dt>
      <dd className="mt-1 font-semibold text-ink wrap-anywhere">{mono && value !== "–" ? <Mono>{value}</Mono> : value}</dd>
    </div>
  );
}
