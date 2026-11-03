import { useI18n } from "../i18n";
import { fmtDateTime } from "../lib/format";
import { phaseLabel, wanLabel } from "../lib/labels";
import { useApi } from "../lib/time";
import { AlertBand, IndicativeNote, RunStateNote, type RunCurrent } from "../components/RunParts";
import { EmptyState, ErrorState, Icon, Mono, Panel, Skeleton, StatusBadge, type IconName } from "../components/ui";

interface NodeRow { vm: string; role: string; up: boolean }
interface Overview {
  nodes: NodeRow[];
  prom_error: string | null;
  hub_status: { wan_state: string; stale: boolean; ts: number } | null;
  wan_state: string | null;
  placement: string | null;
  profile: string | null;
  phase: string;
  stale: boolean;
  ts: number;
}

function NodeCard({ name, up, icon, detail }: { name: string; up: boolean | null; icon: IconName; detail?: string }) {
  const { t } = useI18n();
  return (
    <div className="min-w-0 rounded-lg border border-line bg-surface-2 px-3 py-2.5">
      <div className="flex items-center gap-2 font-medium text-ink">
        <Icon name={icon} size={16} className="shrink-0 text-ink-2" />
        <Mono>{name}</Mono>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {up === null ? (
          <StatusBadge status="neutral" label={t("overview.unknown")} />
        ) : (
          <StatusBadge status={up ? "good" : "critical"} label={up ? t("vm.up") : t("vm.down")} />
        )}
        {detail && <span className="text-xs text-muted">{detail}</span>}
      </div>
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
  const { t, locale } = useI18n();
  const q = useApi<Overview>("/api/overview");
  const run = useApi<RunCurrent>("/api/run/current");
  const d = q.data;
  const byRole = (role: string) => (d?.nodes ?? []).filter((n) => n.role === role);
  const card = (node: NodeRow) => <NodeCard key={node.vm} name={node.vm} up={node.up} icon="server" />;
  const wan = d?.wan_state === "up" || d?.wan_state === "down" ? d.wan_state : null;
  const hubUp = d?.hub_status ? !d.hub_status.stale : byRole("hub").some((n) => n.up) ? true : null;

  return (
    <div className="space-y-5">
      <AlertBand />
      <RunStateNote current={run.data} />
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !d ? (
        <Skeleton lines={6} />
      ) : (
        <Panel title={t("overview.topology_title")} meta={<IndicativeNote />}>
          <dl className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Fact label={t("overview.wan")} value={wan ? wanLabel(t, wan) : "–"} />
            <Fact label={t("overview.profile")} value={d.profile ?? "–"} mono />
            <Fact label={t("overview.placement")} value={d.placement ?? "–"} mono />
            <Fact label={t("overview.phase")} value={phaseLabel(t, d.phase)} />
          </dl>
          {d.prom_error && <div className="mb-4"><EmptyState title={t("errors.prometheus_unavailable")} /></div>}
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
            <Column title={t("overview.hub")}>
              <NodeCard
                name="hub"
                up={hubUp}
                icon="leaf"
                detail={d.hub_status ? t("overview.hub_last", { time: fmtDateTime(locale, d.hub_status.ts) }) : undefined}
              />
            </Column>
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
