import { useI18n } from "../i18n";
import { DASH, ageTone, faultList, lastMessage, rssiTone, show, type Tone } from "../lib/fieldfmt";
import { hubView, type HubLive } from "../lib/hubview";
import { fmtDateTime, fmtDuration, fmtFixed, fmtInt, fmtNum } from "../lib/format";
import { actionLabel, archLabel, wanLabel } from "../lib/labels";
import { Mono, StatusBadge } from "./ui";

export interface Heartbeat { node: string; ts: number; wan_state: string; queue_len: number; stale: boolean; lost: boolean; uptime_s: number | null; buffer_len: number | null; wifi_rssi: number | null; cfg?: string | null }
export interface Reading {
  ts: number; arch: string; soil_moisture: number | null; temp_c: number | null; humidity: number | null;
  soil_moisture_30: number | null; soil_temp_c: number | null; pressure_hpa: number | null; lux: number | null; rain: number | null;
  sensor_faults?: string | null;
  stimulus?: boolean | null; probe_moisture?: number | null;
}
export interface FieldDevice {
  heartbeat: Heartbeat | null;
  reading: Reading | null;
  valve: { action: string; ts: number; decision_ms: number; flow: boolean | null } | null;
  power: { ts: number; current_ma: number | null; voltage_v: number | null; power_mw: number | null; tls: boolean } | null;
  last_seen: number | null;
}
export interface FieldNodes {
  devices: { n1: FieldDevice; n2: FieldDevice };
  hub: { mode: string | null; tls: boolean | null; wan_state: string | null; status_ts: number | null; stale: boolean | null; faults: { ts: number; wan_state: string; queue_len: number }[] };
  live: {
    available: boolean;
    nodewatch: Record<string, { up: boolean | null; last_seen: number | null }>;
    hub: HubLive;
  };
  stale_after: number;
  ts: number;
}

const FAULT_KEY: Record<string, string> = {
  soil_moisture: "field.soil", soil_moisture_30: "field.soil30", soil_temp_c: "field.soil_temp", temp_c: "field.temp",
  humidity: "field.humidity", pressure_hpa: "field.pressure", lux: "field.lux", rain: "field.rain",
};

function Tile({ label, sensor, value, tone = "neutral", small = false }: { label: string; sensor?: string; value: string; tone?: Tone; small?: boolean }) {
  const color = tone === "critical" ? "text-critical" : tone === "warning" ? "text-warning" : "text-ink";
  return (
    <div className="min-w-0 rounded-lg bg-surface-2 px-3 py-2.5">
      <dt className="flex flex-col text-xs font-semibold uppercase tracking-[0.06em] text-ink-2">
        <span className="hyphens-auto">{label}</span>
        {sensor && <span className="font-mono text-2xs font-normal normal-case tracking-normal text-muted">{sensor}</span>}
      </dt>
      <dd className={`num mt-1 font-extrabold leading-tight ${small ? "text-base" : "text-2xl"} ${value === DASH ? "text-muted" : color}`}>{value}</dd>
    </div>
  );
}


function DeviceHeader({ name, role, device, live, now, staleAfter }: {
  name: string; role: string; device: FieldDevice; live: FieldNodes["live"]; now: number; staleAfter: number;
}) {
  const { t, locale } = useI18n();
  const last = lastMessage(now, live.nodewatch[name], device.last_seen);
  const tone = ageTone(last.age, staleAfter);
  const lost = live.nodewatch[name]?.up === false || device.heartbeat?.lost;
  return (
    <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-4 py-3">
      <div>
        <h2 className="flex items-center gap-2 text-lg font-extrabold text-ink"><Mono>{name}</Mono></h2>
        <p className="text-sm text-muted">{role}</p>
      </div>
      <div className="flex flex-col items-end gap-1">
        {lost ? (
          <StatusBadge status="critical" label={t("field.node_lost")} />
        ) : (
          <StatusBadge status={tone === "neutral" ? "neutral" : tone} label={last.age === null ? t("fieldboard.never") : t("fieldboard.age", { age: fmtDuration(t, locale, last.age) })} />
        )}
        {last.source && <span className="text-xs text-muted">{t(last.source === "nodewatch" ? "fieldboard.via_nodewatch" : "fieldboard.via_ingest")}</span>}
      </div>
    </header>
  );
}

function LinkRow({ device }: { device: FieldDevice }) {
  const { t, locale } = useI18n();
  const hb = device.heartbeat;
  const faults = faultList(device.reading?.sensor_faults);
  return (
    <div className="flex flex-col gap-2 border-t border-line px-4 py-3 text-sm">
      <dl className="grid grid-cols-3 gap-2">
        <div><dt className="text-xs text-ink-2">{t("field.rssi")}</dt>
          <dd className={`num font-semibold ${rssiTone(hb?.wifi_rssi) === "critical" ? "text-critical" : rssiTone(hb?.wifi_rssi) === "warning" ? "text-warning" : "text-ink"}`}>
            {show(hb?.wifi_rssi, (v) => t("units.dbm", { value: fmtNum(locale, v, 0) }))}</dd></div>
        <div><dt className="text-xs text-ink-2">{t("field.uptime_label")}</dt>
          <dd className="num font-semibold text-ink">{show(hb?.uptime_s, (v) => fmtDuration(t, locale, v))}</dd></div>
        <div><dt className="text-xs text-ink-2">{t("field.buffer_label")}</dt>
          <dd className="num font-semibold text-ink">{show(hb?.buffer_len, (v) => fmtInt(locale, v))}</dd></div>
      </dl>
      <dl className="grid grid-cols-3 gap-2">
        <div><dt className="text-xs text-ink-2">{t("fieldboard.stimulus")}</dt>
          <dd data-testid="stimulus">{device.reading?.stimulus ? <StatusBadge status="warning" label={t("fieldboard.stimulus_on")} /> : <span className="num font-semibold text-muted">{DASH}</span>}</dd></div>
        <div className="col-span-2"><dt className="text-xs text-ink-2">{t("fieldboard.config")}</dt>
          <dd data-testid="config" className="font-semibold">{hb?.cfg ? <Mono>{hb.cfg}</Mono> : <span className="text-muted">{DASH}</span>}</dd></div>
      </dl>
      {faults.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs font-semibold text-warning">{t("field.failed_sensors")}</span>
          {faults.map((f) => <StatusBadge key={f} status="warning" label={FAULT_KEY[f] ? t(FAULT_KEY[f]) : f} />)}
        </div>
      )}
    </div>
  );
}

function FieldStrip({ data }: { data: FieldNodes }) {
  const { t } = useI18n();
  const view = hubView(data.live.hub);
  const node = (name: string) => data.live.nodewatch[name]?.up;
  const deviceFill = (up: boolean | null | undefined) => (up === false ? "var(--critical)" : "var(--ink)");
  const hubRing = view.ring === "warning" ? "var(--warning)" : view.ring === "muted" ? "var(--muted)" : "var(--station-ring)";
  const tunnelColor = view.tunnel === "idle" ? "var(--l-mgmt)" : "var(--l-wg)";
  const label = view.tunnel === "up" ? t("fieldboard.tunnel_up") : view.tunnel === "down" ? t("fieldboard.tunnel_down")
    : data.live.hub.state === "not_provisioned" ? t("fieldboard.hub_not_provisioned") : t("fieldboard.tunnel_unknown");
  const labelColor = view.tunnel === "down" ? "var(--critical)" : view.tunnel === "up" ? "var(--l-wg)" : "var(--muted)";
  return (
    <svg viewBox="0 0 900 130" className="transit-map mx-auto block h-auto w-full max-w-[760px]" role="img" aria-label={t("fieldboard.strip_caption")}>
      <path d="M200 32 L240 32 L410 65" fill="none" stroke="var(--l-field)" strokeWidth={3} strokeDasharray="1 7" strokeLinecap="round" />
      <path d="M200 98 L240 98 L410 65" fill="none" stroke="var(--l-field)" strokeWidth={3} strokeDasharray="1 7" strokeLinecap="round" />
      <path d="M430 65 L800 65" stroke={tunnelColor} strokeWidth={view.tunnel === "idle" ? 4 : 6}
        strokeDasharray={view.tunnel === "idle" ? "6 8" : "12 8"} strokeOpacity={view.tunnel === "down" ? 0.35 : 1} />
      {view.cross && (
        <g transform="translate(615 65)">
          <rect x={-14} y={-14} width={28} height={28} rx={6} fill="var(--station)" />
          <path d="M-8 -8 L8 8 M8 -8 L-8 8" stroke="var(--critical)" strokeWidth={4} strokeLinecap="round" />
        </g>
      )}
      <rect x={184} y={24} width={16} height={16} rx={3} fill={deviceFill(node("n1"))} />
      <rect x={184} y={90} width={16} height={16} rx={3} fill={deviceFill(node("n2"))} />
      <circle cx={420} cy={65} r={13} fill="var(--station)" stroke={hubRing} strokeWidth={4.5} strokeDasharray={view.ring === "muted" ? "4 4" : undefined} />
      <circle cx={810} cy={65} r={13} fill="var(--station)" stroke="var(--station-ring)" strokeWidth={4.5} />
      <text x={172} y={38} textAnchor="end" fontSize={18} fontWeight={800} fill="var(--ink)">{"n1"}</text>
      <text x={172} y={104} textAnchor="end" fontSize={18} fontWeight={800} fill="var(--ink)">{"n2"}</text>
      <text x={420} y={36} textAnchor="middle" fontSize={18} fontWeight={800} fill="var(--ink)">{"hub"}</text>
      <text x={810} y={36} textAnchor="middle" fontSize={18} fontWeight={800} fill="var(--ink)">{"access"}</text>
      <text x={300} y={124} textAnchor="middle" fontSize={12} fill="var(--muted)">{t("fieldboard.wifi")}</text>
      <text x={615} y={104} textAnchor="middle" fontSize={12} fontWeight={600} fill={labelColor}>{label}</text>
    </svg>
  );
}

export function FieldBoard({ data }: { data: FieldNodes }) {
  const { t, locale } = useI18n();
  const n1 = data.devices.n1;
  const n2 = data.devices.n2;
  const r1 = n1.reading;
  const r2 = n2.reading;
  const pct = (v: number) => `${fmtNum(locale, v, 1)} %`;
  const celsius = (v: number) => t("units.celsius", { value: fmtFixed(locale, v, 1) });
  const pump = n1.valve ? actionLabel(t, n1.valve.action) : DASH;
  const flow = n1.valve?.flow === null || n1.valve?.flow === undefined ? DASH : n1.valve.flow ? t("fieldboard.flow_yes") : t("fieldboard.flow_no");
  return (
    <div className="space-y-4">
      <section aria-labelledby="field-strip" className="rounded-xl border border-line bg-surface">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h2 id="field-strip" className="font-semibold text-ink">{t("fieldboard.strip_title")}</h2>
          <div className="flex flex-wrap gap-2">
            {hubView(data.live.hub).badges.map((b) => <StatusBadge key={b.key + b.tone} status={b.tone} label={t(b.key)} />)}
          </div>
        </header>
        <div className="px-4 py-2"><FieldStrip data={data} /></div>
      </section>
      <div className="grid gap-4 xl:grid-cols-[1.15fr_1fr_0.85fr]">
        <section aria-label="n1" className="flex flex-col rounded-xl border border-line bg-surface">
          <DeviceHeader name="n1" role={t("transit.esp32_field")} device={n1} live={data.live} now={data.ts} staleAfter={data.stale_after} />
          <dl className="grid grid-cols-2 gap-2 p-4 sm:grid-cols-3">
            <Tile label={t("fieldboard.soil10")} value={show(r1?.soil_moisture, pct)} />
            {r1?.stimulus && <Tile label={t("fieldboard.probe10")} value={show(r1?.probe_moisture, pct)} />}
            <Tile label={t("field.soil30")} value={show(r1?.soil_moisture_30, pct)} />
            <Tile label={t("field.soil_temp")} sensor="DS18B20" value={show(r1?.soil_temp_c, celsius)} />
            <Tile label={t("field.pump")} value={pump} tone={n1.valve?.action === "open" ? "good" : "neutral"} />
            <Tile label={t("fieldboard.flow")} value={flow} tone={n1.valve?.flow === false ? "warning" : "neutral"} />
            <Tile label={t("fieldboard.decision")} value={show(n1.valve?.decision_ms, (v) => t("units.ms", { value: fmtNum(locale, v, 1) }))} />
            <Tile label={t("energy.power")} sensor="INA219" value={show(n1.power?.power_mw, (v) => t("units.mw", { value: fmtNum(locale, v, 0) }))} />
            <Tile label={t("energy.current")} sensor="INA219" value={show(n1.power?.current_ma, (v) => t("units.ma", { value: fmtNum(locale, v, 1) }))} />
            <Tile label={t("energy.voltage")} sensor="INA219" value={show(n1.power?.voltage_v, (v) => t("units.volt", { value: fmtFixed(locale, v, 2) }))} />
          </dl>
          <div className="mt-auto"><LinkRow device={n1} /></div>
        </section>
        <section aria-label="n2" className="flex flex-col rounded-xl border border-line bg-surface">
          <DeviceHeader name="n2" role={t("transit.esp32_climate")} device={n2} live={data.live} now={data.ts} staleAfter={data.stale_after} />
          <dl className="grid grid-cols-2 gap-2 p-4">
            <Tile label={t("field.temp")} sensor="BME280" value={show(r2?.temp_c, celsius)} />
            <Tile label={t("field.humidity")} sensor="BME280" value={show(r2?.humidity, pct)} />
            <Tile label={t("field.pressure")} sensor="BME280" value={show(r2?.pressure_hpa, (v) => t("units.hpa", { value: fmtNum(locale, v, 1) }))} />
            <Tile label={t("field.lux")} sensor="BH1750" value={show(r2?.lux, (v) => t("units.lux", { value: fmtNum(locale, v, 0) }))} />
            <Tile label={t("field.rain")} value={show(r2?.rain, pct)} />
          </dl>
          <div className="mt-auto"><LinkRow device={n2} /></div>
        </section>
        <section aria-label="hub" className="flex flex-col rounded-xl border border-line bg-surface">
          <header className="border-b border-line px-4 py-3">
            <h2 className="text-lg font-extrabold text-ink"><Mono>{"hub"}</Mono></h2>
            <p className="text-sm text-muted">{t("fieldboard.hub_role")}</p>
          </header>
          <dl className="grid grid-cols-2 gap-2 p-4">
            <Tile label={t("field.hub_mode")} value={data.hub.mode ? archLabel(t, data.hub.mode) : DASH} />
            <Tile label={t("energy.tls")} value={data.hub.tls === null ? DASH : data.hub.tls ? t("energy.tls_on") : t("energy.tls_off")} />
            <Tile label={t("fieldboard.wan")} value={data.hub.wan_state ? wanLabel(t, data.hub.wan_state) : DASH}
              tone={data.hub.wan_state === "down" ? "critical" : "neutral"} />
            <Tile label={t("field.last_seen")} small value={data.hub.status_ts ? fmtDateTime(locale, data.hub.status_ts) : DASH} />
          </dl>
          <div className="border-t border-line px-4 py-3">
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-[0.06em] text-ink-2">{t("field.fault_events")}</h3>
            {data.hub.faults.length === 0 ? (
              <p className="text-sm text-muted">{t("field.no_fault_events")}</p>
            ) : (
              <ul className="text-sm">
                {data.hub.faults.slice(0, 5).map((f) => (
                  <li key={f.ts} className="num flex justify-between gap-3 border-b border-line py-1 last:border-0">
                    <span>{fmtDateTime(locale, f.ts)}</span>
                    <span>{t("field.wan_state", { state: wanLabel(t, f.wan_state) })}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
