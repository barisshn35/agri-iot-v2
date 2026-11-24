import { useI18n } from "../i18n";
import { healthLabel, jobLabel, serviceLabel } from "../lib/labels";
import type { LineKind, MapSegment, MapStation, Point, TransitMap as Layout } from "../lib/transit";

const LINE_VAR: Record<LineKind, string> = {
  "field-net": "var(--l-field)",
  "wan-a": "var(--l-wan-a)",
  "wan-b": "var(--l-wan-b)",
  "mgmt-net": "var(--l-mgmt)",
  wireguard: "var(--l-wg)",
  wifi: "var(--l-field)",
};

function path(points: Point[]): string {
  return points.map((p, i) => `${i === 0 ? "M" : "L"}${p[0]} ${p[1]}`).join(" ");
}

function longestMid(points: Point[]): Point {
  let best: [Point, Point] = [points[0], points[1]];
  let length = 0;
  for (let i = 1; i < points.length; i += 1) {
    const d = Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
    if (d > length) {
      length = d;
      best = [points[i - 1], points[i]];
    }
  }
  return [(best[0][0] + best[1][0]) / 2, (best[0][1] + best[1][1]) / 2];
}

function Line({ seg }: { seg: MapSegment }) {
  const color = LINE_VAR[seg.kind];
  const d = path(seg.points);
  if (seg.kind === "mgmt-net") return <path d={d} fill="none" stroke={color} strokeWidth={2} strokeDasharray="2 6" strokeLinecap="round" />;
  if (seg.kind === "wireguard") return <path d={d} fill="none" stroke={color} strokeWidth={5} strokeDasharray="10 7" />;
  if (seg.kind === "wifi") return <path d={d} fill="none" stroke={color} strokeWidth={3} strokeDasharray="1 6" strokeLinecap="round" />;
  const mid = longestMid(seg.points);
  return (
    <g>
      <path d={d} fill="none" stroke={color} strokeWidth={seg.inService ? 10 : 5} strokeOpacity={seg.inService ? 1 : 0.55}
        strokeLinejoin="round" strokeLinecap="round" />
      {seg.broken && (
        <g transform={`translate(${mid[0]} ${mid[1]})`}>
          <rect x={-14} y={-14} width={28} height={28} rx={6} fill="var(--station)" />
          <path d="M-8 -8 L8 8 M8 -8 L-8 8" stroke="var(--critical)" strokeWidth={4} strokeLinecap="round" />
        </g>
      )}
    </g>
  );
}

function LineTag({ seg, label }: { seg: MapSegment; label: string }) {
  if (seg.kind === "mgmt-net" || seg.kind === "wifi" || seg.id.startsWith("field-net:") && !seg.id.endsWith(":edge1")) return null;
  const [x, y] = longestMid(seg.points);
  const w = label.length * 7.4 + 16;
  const below = seg.kind === "field-net" || seg.kind === "wan-a";
  const ty = seg.broken ? y + 30 : below ? y + 26 : y;
  return (
    <g transform={`translate(${x} ${ty})`}>
      <rect x={-w / 2} y={-11} width={w} height={22} rx={11} fill={LINE_VAR[seg.kind]} />
      <text textAnchor="middle" y={4.5} fontSize={12.5} fontWeight={700} fill={`var(--tag-${seg.kind})`}>{label}</text>
    </g>
  );
}

function Glyph({ state, x, y }: { state: string; x: number; y: number }) {
  if (state === "running") return <path d={`M${x - 4} ${y} l3 3 l6 -7`} fill="none" stroke="var(--good)" strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round" />;
  if (state === "down") return <path d={`M${x - 4} ${y - 4} l8 8 M${x + 4} ${y - 4} l-8 8`} stroke="var(--critical)" strokeWidth={2.2} strokeLinecap="round" />;
  return <circle cx={x} cy={y} r={3.6} fill="none" stroke="var(--muted)" strokeWidth={1.6} />;
}

function Marker({ s }: { s: MapStation }) {
  if (s.kind === "esp32") return <rect x={s.x - 8} y={s.y - 8} width={16} height={16} rx={3} fill="var(--ink)" />;
  if (s.health === "down") {
    return (
      <g>
        <circle cx={s.x} cy={s.y} r={14} fill="var(--critical)" />
        <rect x={s.x - 8} y={s.y - 2.5} width={16} height={5} rx={1} fill="#ffffff" />
      </g>
    );
  }
  const dashed = s.health === "not_provisioned" || s.health === "unknown";
  const ring = s.down.length > 0 ? "var(--critical)" : s.health === "unreachable" ? "var(--warning)" : dashed ? "var(--muted)" : "var(--station-ring)";
  if (s.interchange) {
    return <rect x={s.x - 26} y={s.y - 13} width={52} height={26} rx={13} fill="var(--station)" stroke={ring} strokeWidth={4.5} />;
  }
  return (
    <g>
      <circle cx={s.x} cy={s.y} r={12} fill="var(--station)" stroke={ring} strokeWidth={4.5} strokeDasharray={dashed ? "4 4" : undefined} />
      {s.health === "unreachable" && <path d={`M${s.x - 6} ${s.y + 6} L${s.x + 6} ${s.y - 6}`} stroke="var(--warning)" strokeWidth={3} strokeLinecap="round" />}
    </g>
  );
}

function Label({ s, healthText, subtitle }: { s: MapStation; healthText: string; subtitle: string | null }) {
  const { t } = useI18n();
  const quiet = s.health === "not_provisioned" || s.health === "unknown" || s.health === "down";
  const shown = quiet ? [] : s.services.filter((sv) => sv.job !== "cadvisor" && sv.job !== "mosquitto-exporter" && sv.job !== "nodewatch");
  const anchor = s.label === "left" ? "end" : s.label === "right" ? "start" : "middle";
  const dx = s.label === "left" ? -26 : s.label === "right" ? 26 : 0;
  const lines = shown.length;
  const baseY = s.label === "above" ? s.y - 30 - lines * 17 : s.label === "below" ? s.y + 38 : s.y - 4 - (lines * 17) / 2;
  const x = s.x + dx;
  const gx = anchor === "end" ? x - 4 : anchor === "middle" ? x - 44 : x + 4;
  const tx = anchor === "end" ? x - 14 : anchor === "middle" ? x - 34 : x + 14;
  const tone = s.health === "down" ? "var(--critical)" : s.health === "unreachable" ? "var(--warning)" : "var(--muted)";
  return (
    <g>
      <text x={x} y={baseY} textAnchor={anchor} fontSize={17} fontWeight={800} fill="var(--ink)">
        {s.name}
        <tspan dx={8} fontSize={12.5} fontWeight={600} fill={tone}>{healthText}</tspan>
      </text>
      {subtitle && <text x={x} y={baseY + 16} textAnchor={anchor} fontSize={12} fill="var(--muted)">{subtitle}</text>}
      {shown.map((sv, i) => {
        const y = baseY + (subtitle ? 16 : 0) + 18 + i * 17;
        return (
          <g key={sv.job}>
            <Glyph state={sv.state} x={anchor === "end" ? x - 4 : gx} y={y - 4} />
            <text x={anchor === "end" ? x - 14 : tx} y={y} textAnchor={anchor === "middle" ? "start" : anchor} fontSize={12.5}
              fill={sv.state === "down" ? "var(--critical)" : sv.state === "running" ? "var(--ink-2)" : "var(--muted)"}
              fontWeight={sv.state === "down" ? 700 : 400}>
              {`${jobLabel(t, sv.job)} ·\u2009${serviceLabel(t, sv.state)}`}
            </text>
          </g>
        );
      })}
    </g>
  );
}

export function TransitMap({ layout, caption }: { layout: Layout; caption: string }) {
  const { t } = useI18n();
  const lineLabel: Record<LineKind, string> = {
    "field-net": "field-net", "wan-a": "wan-a", "wan-b": "wan-b", "mgmt-net": "mgmt-net", wireguard: "WireGuard", wifi: "Wi-Fi",
  };
  const order: LineKind[] = ["mgmt-net", "wifi", "wireguard", "wan-b", "wan-a", "field-net"];
  const segments = [...layout.segments].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
  const subtitle = (s: MapStation) => (s.kind === "esp32" ? t(s.role === "climate" ? "transit.esp32_climate" : "transit.esp32_field") : null);
  return (
    <svg viewBox={`0 0 ${layout.width} ${layout.height}`} className="transit-map block h-auto w-full font-sans" role="img" aria-label={caption}>
      {segments.map((seg) => <Line key={seg.id} seg={seg} />)}
      {segments.map((seg) => <LineTag key={`tag-${seg.id}`} seg={seg} label={lineLabel[seg.kind]} />)}
      {layout.stations.map((s) => (
        <g key={s.name} tabIndex={0} aria-label={`${s.name}: ${s.kind === "esp32" ? subtitle(s) : healthLabel(t, s.health)}`} className="outline-none focus-visible:[&>g:first-child]:opacity-80">
          <title>{s.name}</title>
          <Marker s={s} />
          <Label s={s} healthText={s.kind === "esp32" ? "" : healthLabel(t, s.health)} subtitle={subtitle(s)} />
        </g>
      ))}
    </svg>
  );
}
