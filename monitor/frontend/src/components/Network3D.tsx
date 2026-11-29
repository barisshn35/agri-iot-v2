import { useEffect, useMemo, useState, type ComponentType } from "react";
import { useI18n } from "../i18n";
import { DASH, lastMessage, show } from "../lib/fieldfmt";
import { fmtDuration, fmtNum, fmtPct } from "../lib/format";
import { healthLabel } from "../lib/labels";
import { CAMERAS, buildScene } from "../lib/scene3d";
import { useTheme } from "../lib/theme";
import { useApi } from "../lib/time";
import type { FieldNodes } from "./FieldBoard";
import type { Topology3DProps } from "./Topology3D";
import type { StatusResp } from "./StatusParts";
import { HealthBadge, ServiceChip } from "./StatusParts";
import { TransitMap } from "./TransitMap";
import { layoutTransit } from "../lib/transit";
import { Icon, Mono, Segmented, Skeleton } from "./ui";

type CameraName = keyof typeof CAMERAS;
interface LoadedModule { default: ComponentType<Topology3DProps> }
interface Loader { (): Promise<LoadedModule> }

const defaultLoader: Loader = () => import("./Topology3D");

const LAYER_KEY: Record<string, string> = {
  field: "layer.field", edge: "layer.edge", fog: "layer.fog", wan: "layer.wan", cloud: "layer.cloud", mgmt: "layer.mgmt",
};

interface VmMetrics { vm: string; cpu: number | null; ram: number | null; offset_ms: number | null }

function reducedMotion(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function SidePanel({ data, name, onClose }: { data: StatusResp; name: string; onClose: () => void }) {
  const { t, locale } = useI18n();
  const row = data.vms.find((v) => v.vm === name);
  const metrics = useApi<{ vms: VmMetrics[] }>(row ? "/api/vms" : null);
  const m = metrics.data?.vms.find((v) => v.vm === name);
  const node = data.topology.nodes.find((n) => n.name === name);
  const field = useApi<FieldNodes>(node?.kind === "esp32" ? "/api/field/nodes" : null);
  const device = name === "n1" || name === "n2" ? field.data?.devices[name] : undefined;
  const last = field.data && device ? lastMessage(field.data.ts, field.data.live.nodewatch[name], device.last_seen) : null;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <aside aria-label={name} className="side-panel absolute inset-y-3 right-3 z-10 flex w-80 max-w-[85%] flex-col overflow-y-auto rounded-xl border border-line-strong bg-surface shadow-[0_18px_40px_-18px_rgba(0,0,0,0.45)]">
      <header className="flex items-start justify-between gap-3 border-b border-line px-4 py-3">
        <div>
          <h3 className="text-lg font-extrabold text-ink"><Mono>{name}</Mono></h3>
          <p className="text-sm text-muted">{node ? t(LAYER_KEY[node.layer] ?? "layer.mgmt") : ""}</p>
        </div>
        <button type="button" autoFocus onClick={onClose} aria-label={t("topology3d.close")}
          className="flex h-9 w-9 items-center justify-center rounded-md text-ink-2 hover:bg-surface-2 hover:text-ink">
          <Icon name="x" size={16} />
        </button>
      </header>
      {row ? (
        <div className="flex flex-col gap-3 px-4 py-3">
          <HealthBadge health={row.health} />
          <ul className="flex flex-wrap gap-1.5">
            {row.services.map((s) => <li key={s.job}><ServiceChip service={s} /></li>)}
          </ul>
          <dl className="grid grid-cols-3 gap-2 text-sm">
            <div><dt className="text-xs text-ink-2">{t("vm.cpu")}</dt><dd className="num font-semibold text-ink">{show(m?.cpu, (v) => fmtPct(locale, v, 0))}</dd></div>
            <div><dt className="text-xs text-ink-2">{t("vm.ram")}</dt><dd className="num font-semibold text-ink">{show(m?.ram, (v) => fmtPct(locale, v, 0))}</dd></div>
            <div><dt className="text-xs text-ink-2">{t("vm.offset")}</dt><dd className="num font-semibold text-ink">{show(m?.offset_ms, (v) => t("units.ms", { value: fmtNum(locale, v, 2) }))}</dd></div>
          </dl>
        </div>
      ) : (
        <div className="px-4 py-3 text-sm text-ink-2">
          <p>{t(node?.role === "climate" ? "transit.esp32_climate" : "transit.esp32_field")}</p>
          <p className="mt-2 font-semibold text-ink">
            {t("topology3d.last_message")} {last?.age == null ? DASH : fmtDuration(t, locale, last.age)}
          </p>
        </div>
      )}
    </aside>
  );
}

export function Network3D({ data, still, loader = defaultLoader, onFallback }: {
  data: StatusResp; still: boolean; loader?: Loader; onFallback: () => void;
}) {
  const { t } = useI18n();
  const { version } = useTheme();
  const [camera, setCamera] = useState<CameraName>("iso");
  const [selected, setSelected] = useState<string | null>(null);
  const [Component, setComponent] = useState<ComponentType<Topology3DProps> | null>(null);
  const reduced = reducedMotion();
  useEffect(() => {
    let alive = true;
    loader().then((mod) => { if (alive) setComponent(() => mod.default); }).catch(() => { if (alive) onFallback(); });
    return () => { alive = false; };
  }, [loader, onFallback]);
  const scene = useMemo(() => buildScene({
    topology: data.topology, vms: data.vms, mode: data.mode, placement: data.placement, wanState: data.run.wan_state,
    rates: { "field-net": data.rates?.["field-net"] ?? null, "wan-a": data.rates?.["wan-a"] ?? null, "wan-b": data.rates?.["wan-b"] ?? null },
  }), [data]);
  const labels = useMemo(() => Object.fromEntries(scene.nodes.map((n) => [n.name, n.kind === "esp32" ? n.name : `${n.name} – ${healthLabel(t, n.health)}`])), [scene, t]);
  const shownCamera: CameraName = still ? "iso" : camera;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented label={t("topology3d.camera")} value={shownCamera} onChange={setCamera}
          options={[
            { value: "iso", label: t("topology3d.iso") },
            { value: "front", label: t("topology3d.front") },
            { value: "top", label: t("topology3d.top") },
          ]} />
        <p className="text-xs text-muted">{t("topology3d.hint")}</p>
      </div>
      <div className="relative">
        {Component ? (
          <Component scene={scene} camera={shownCamera} selected={selected} onSelect={setSelected} still={still}
            reduced={reduced} themeVersion={version} labels={labels} onError={onFallback} />
        ) : (
          <Skeleton lines={8} />
        )}
        {selected && <SidePanel data={data} name={selected} onClose={() => setSelected(null)} />}
      </div>
      <nav aria-label={t("topology3d.stations")}>
        <ul className="flex flex-wrap gap-1.5"
          onKeyDown={(e) => {
            if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
            const buttons = Array.from(e.currentTarget.querySelectorAll("button"));
            const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
            const next = buttons[(index + (e.key === "ArrowRight" ? 1 : buttons.length - 1)) % buttons.length];
            next?.focus();
            e.preventDefault();
          }}>
          {scene.nodes.map((n) => (
            <li key={n.name}>
              <button type="button" aria-pressed={selected === n.name} onClick={() => setSelected(selected === n.name ? null : n.name)}
                className={`min-h-8 rounded-md px-2.5 font-mono text-sm ${selected === n.name ? "bg-ink text-on-accent" : "bg-surface-2 text-ink-2 hover:text-ink"}`}>
                {n.name}
              </button>
            </li>
          ))}
        </ul>
      </nav>
    </div>
  );
}

export function FallbackMap({ data }: { data: StatusResp }) {
  const { t } = useI18n();
  const layout = useMemo(() => layoutTransit({ topology: data.topology, vms: data.vms, mode: data.mode, placement: data.placement, wanState: data.run.wan_state }), [data]);
  return (
    <div className="flex flex-col gap-2">
      <p role="status" className="rounded-md bg-warning-soft px-3 py-2 text-sm text-ink">{t("topology3d.fallback")}</p>
      <TransitMap layout={layout} caption={t("network.map_caption")} />
    </div>
  );
}
