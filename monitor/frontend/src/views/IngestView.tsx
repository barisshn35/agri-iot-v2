import { useI18n, type T } from "../i18n";
import { fmtDateTime, fmtDuration, fmtInt } from "../lib/format";
import { brokerLabel, rejectLabel, tableLabel } from "../lib/labels";
import { useApi } from "../lib/time";
import { EmptyState, ErrorState, Mono, Panel, Skeleton, StatusBadge, SCROLL_FOCUS, scrollable } from "../components/ui";

type BrokerName = "fog" | "cloud" | "hub";
const BROKERS: BrokerName[] = ["fog", "cloud", "hub"];
const REQUIRED: BrokerName[] = ["fog", "cloud"];

interface BrokerState {
  enabled: boolean;
  connected: boolean;
  last_connect: number | null;
  last_disconnect: number | null;
  reconnects: number;
}

export interface IngestStatus {
  accepted: Record<BrokerName, number>;
  duplicates: Record<BrokerName, number>;
  rejected: Record<string, number>;
  topics: { topic: string; broker: string; ok: number; error: number; last: number | null }[];
  brokers: Record<BrokerName, BrokerState>;
  configured: Record<BrokerName, boolean>;
  tables: Record<string, number>;
  gate: { connected: boolean; allowed: boolean; brokers: Record<BrokerName, boolean> };
  ts: number;
}

const sum = (o: Record<string, number>) => Object.values(o).reduce((a, b) => a + b, 0);

export function ingestBadge(s: IngestStatus | null): { status: "good" | "critical" | "neutral"; key: string } {
  if (!s) return { status: "neutral", key: "ingest.unknown" };
  if (!s.gate.allowed) return s.gate.connected ? { status: "critical", key: "ingest.still_connected" } : { status: "neutral", key: "ingest.closed_for_run" };
  const configured = BROKERS.filter((b) => s.configured[b]);
  if (configured.length === 0) return { status: "neutral", key: "ingest.none_configured" };
  if (configured.some((b) => !s.gate.brokers[b])) return { status: "critical", key: "ingest.some_disconnected" };
  return REQUIRED.every((b) => s.configured[b])
    ? { status: "good", key: "ingest.all_connected" }
    : { status: "neutral", key: "ingest.some_disconnected" };
}

function brokerBadge(t: T, s: IngestStatus, name: BrokerName) {
  const broker = brokerLabel(t, name);
  if (!s.configured[name]) return <StatusBadge status="neutral" label={t("ingest.disabled", { broker })} />;
  if (!s.gate.allowed && !s.gate.brokers[name]) return <StatusBadge status="neutral" label={t("ingest.closed", { broker })} />;
  return s.gate.brokers[name]
    ? <StatusBadge status="good" label={t("ingest.connected", { broker })} />
    : <StatusBadge status="critical" label={t("ingest.disconnected", { broker })} />;
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg bg-surface-2 p-3">
      <dt className="text-sm text-ink-2">{label}</dt>
      <dd className="num mt-1 text-2xl font-semibold text-ink">{value}</dd>
    </div>
  );
}

export function IngestView() {
  const { t, locale } = useI18n();
  const q = useApi<IngestStatus>("/api/ingest/status");
  const d = q.data;
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (!d) return <Skeleton lines={8} />;
  const anyConfigured = BROKERS.some((b) => d.configured[b]);

  return (
    <div className="space-y-5">
      <Panel title={t("ingest.title")} meta={t("ingest.meta")}>
        <ul className="mb-4 space-y-2">
          {BROKERS.map((name) => {
            const state = d.brokers[name];
            return (
              <li key={name} className="flex flex-wrap items-center gap-x-4 gap-y-2">
                {brokerBadge(t, d, name)}
                {state.last_connect && (
                  <span className="num text-sm text-ink-2">{t("ingest.last_connect", { time: fmtDateTime(locale, state.last_connect) })}</span>
                )}
                {state.reconnects > 0 && (
                  <span className="num text-sm text-ink-2">{t("ingest.reconnects", { count: fmtInt(locale, state.reconnects) })}</span>
                )}
              </li>
            );
          })}
        </ul>
        <dl className="grid grid-cols-1 gap-3 min-[420px]:grid-cols-2 lg:grid-cols-5">
          <Stat label={t("ingest.accepted_fog")} value={fmtInt(locale, d.accepted.fog)} />
          <Stat label={t("ingest.accepted_cloud")} value={fmtInt(locale, d.accepted.cloud)} />
          <Stat label={t("ingest.accepted_hub")} value={fmtInt(locale, d.accepted.hub)} />
          <Stat label={t("ingest.duplicates")} value={fmtInt(locale, sum(d.duplicates))} />
          <Stat label={t("ingest.rejected")} value={fmtInt(locale, sum(d.rejected))} />
        </dl>
      </Panel>

      <div className="grid gap-5 lg:grid-cols-2">
        <Panel title={t("ingest.rejected_title")}>
          {Object.keys(d.rejected).length === 0 ? (
            <EmptyState title={t("ingest.no_rejections")} />
          ) : (
            <table className="w-full text-sm">
              <caption className="sr-only">{t("ingest.rejected_title")}</caption>
              <thead>
                <tr className="border-b border-line text-left text-ink-2">
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("ingest.reason")}</th>
                  <th scope="col" className="py-2 text-right font-semibold">{t("ingest.count")}</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(d.rejected).sort((a, b) => b[1] - a[1]).map(([code, n]) => (
                  <tr key={code} className="border-b border-line last:border-0">
                    <td className="py-2 pr-3">{rejectLabel(t, code)}</td>
                    <td className="num py-2 text-right">{fmtInt(locale, n)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
        <Panel title={t("ingest.tables_title")} meta={t("ingest.tables_meta")}>
          <table className="w-full text-sm">
            <caption className="sr-only">{t("ingest.tables_title")}</caption>
            <thead>
              <tr className="border-b border-line text-left text-ink-2">
                <th scope="col" className="py-2 pr-3 font-semibold">{t("ingest.table")}</th>
                <th scope="col" className="py-2 text-right font-semibold">{t("ingest.rows")}</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(d.tables).map(([name, n]) => (
                <tr key={name} className="border-b border-line last:border-0">
                  <td className="py-2 pr-3">{tableLabel(t, name)}</td>
                  <td className="num py-2 text-right">{fmtInt(locale, n)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
      </div>

      <Panel title={t("ingest.topics_title")} meta={t("ingest.topics_meta")}>
        {d.topics.length === 0 ? (
          <EmptyState title={t("ingest.no_topics")} hint={anyConfigured ? undefined : t("ingest.no_topics_hint")} />
        ) : (
          <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
            <table className="w-full min-w-[620px] text-sm">
              <caption className="sr-only">{t("ingest.topics_title")}</caption>
              <thead>
                <tr className="border-b border-line text-left text-ink-2">
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("ingest.topic")}</th>
                  <th scope="col" className="py-2 pr-3 font-semibold">{t("ingest.broker")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("ingest.ok")}</th>
                  <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("ingest.errors")}</th>
                  <th scope="col" className="py-2 font-semibold">{t("ingest.last_message")}</th>
                </tr>
              </thead>
              <tbody>
                {d.topics.map((tp) => (
                  <tr key={`${tp.topic}-${tp.broker}`} className="border-b border-line last:border-0">
                    <td className="py-2 pr-3"><Mono>{tp.topic}</Mono></td>
                    <td className="py-2 pr-3">{brokerLabel(t, tp.broker)}</td>
                    <td className="num py-2 pr-3 text-right">{fmtInt(locale, tp.ok)}</td>
                    <td className="num py-2 pr-3 text-right">{fmtInt(locale, tp.error)}</td>
                    <td className="num py-2">
                      {tp.last ? (
                        <>
                          {fmtDateTime(locale, tp.last)}
                          <span className="block text-xs text-muted">{t("ingest.ago", { age: fmtDuration(t, locale, d.ts - tp.last) })}</span>
                        </>
                      ) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}
