import { useI18n } from "../i18n";
import { healthLabel, jobLabel } from "../lib/labels";
import { HealthBadge, ServiceChip, type StatusResp, type VmRow } from "./StatusParts";
import { Mono, SCROLL_FOCUS, scrollable } from "./ui";

const LAYER_KEY: Record<string, string> = {
  field: "layer.field", edge: "layer.edge", fog: "layer.fog", wan: "layer.wan", cloud: "layer.cloud", mgmt: "layer.mgmt",
};
const LAYER_NOTE: Record<string, string> = {
  field: "layer.field_note", edge: "layer.edge_note", fog: "layer.fog_note", wan: "layer.wan_note", cloud: "layer.cloud_note",
  mgmt: "layer.mgmt_note",
};
const HIDDEN = new Set(["cadvisor", "mosquitto-exporter", "nodewatch"]);

function shown(row: VmRow) {
  return row.services.filter((s) => !HIDDEN.has(s.job) || s.state === "down");
}

function NodeTile({ row }: { row: VmRow }) {
  const quiet = row.health === "not_provisioned" || row.health === "unknown";
  const bad = row.health === "down";
  return (
    <div className={`min-w-44 rounded-lg px-3 py-2.5 ${bad ? "bg-critical-soft ring-1 ring-critical" : quiet ? "bg-surface-2" : "bg-surface ring-1 ring-line-strong"}`}>
      <div className="flex items-center justify-between gap-3">
        <Mono>{row.vm}</Mono>
        <HealthBadge health={row.health} />
      </div>
      {shown(row).length > 0 && (
        <ul className="mt-2 flex flex-wrap gap-1.5">
          {shown(row).map((s) => <li key={s.job}><ServiceChip service={s} /></li>)}
        </ul>
      )}
    </div>
  );
}

function DeviceTile({ name, role }: { name: string; role: string }) {
  const { t } = useI18n();
  return (
    <div className="min-w-36 rounded-lg bg-surface px-3 py-2.5 ring-1 ring-line">
      <Mono>{name}</Mono>
      <p className="text-sm text-muted">{t(role === "climate" ? "transit.esp32_climate" : "transit.esp32_field")}</p>
    </div>
  );
}

export function LayerLanes({ data }: { data: StatusResp }) {
  const { t } = useI18n();
  const active = data.mode === "run" ? data.placement : null;
  return (
    <ol className="flex flex-col gap-2">
      {data.topology.layers.map((layer) => {
        const rows = data.vms.filter((v) => v.layer === layer);
        const devices = data.topology.nodes.filter((n) => n.kind === "esp32" && n.layer === layer);
        const lifted = active === layer;
        return (
          <li key={layer} className={`grid gap-3 rounded-lg px-3 py-3 sm:grid-cols-[150px_1fr] ${lifted ? "bg-surface shadow-[0_6px_18px_-8px_rgba(0,0,0,0.35)] ring-2 ring-ink" : "bg-surface-2/60"}`}>
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-[0.08em] text-ink">{t(LAYER_KEY[layer] ?? layer)}</h3>
              <p className="text-xs text-muted">{t(LAYER_NOTE[layer] ?? layer)}</p>
              {lifted && <p className="mt-1.5 inline-block rounded-sm bg-ink px-1.5 py-0.5 text-xs font-semibold text-on-accent">{t("layer.in_service")}</p>}
            </div>
            <div className="flex flex-wrap gap-2">
              {rows.map((row) => <NodeTile key={row.vm} row={row} />)}
              {devices.map((d) => <DeviceTile key={d.name} name={d.name} role={d.role} />)}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function StatusTable({ data }: { data: StatusResp }) {
  const { t } = useI18n();
  return (
    <div {...scrollable(t("a11y.scroll_table"))} className={`overflow-x-auto ${SCROLL_FOCUS}`}>
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{t("network.table_caption")}</caption>
        <thead>
          <tr className="border-b border-line-strong text-left text-xs uppercase tracking-[0.06em] text-ink-2">
            <th scope="col" className="py-2 pr-4 font-semibold">{t("network.col_vm")}</th>
            <th scope="col" className="py-2 pr-4 font-semibold">{t("network.col_layer")}</th>
            <th scope="col" className="py-2 pr-4 font-semibold">{t("network.col_health")}</th>
            <th scope="col" className="py-2 font-semibold">{t("network.col_services")}</th>
          </tr>
        </thead>
        <tbody>
          {data.vms.map((row) => (
            <tr key={row.vm} className="border-b border-line align-top">
              <th scope="row" className="py-2.5 pr-4 text-left font-normal"><Mono>{row.vm}</Mono></th>
              <td className="py-2.5 pr-4 text-ink-2">{t(LAYER_KEY[row.layer] ?? row.layer)}</td>
              <td className="py-2.5 pr-4"><HealthBadge health={row.health} /></td>
              <td className="py-2.5">
                <ul className="flex flex-wrap gap-1.5" aria-label={`${row.vm} ${healthLabel(t, row.health)}`}>
                  {row.services.map((s) => <li key={s.job} title={jobLabel(t, s.job)}><ServiceChip service={s} /></li>)}
                </ul>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
