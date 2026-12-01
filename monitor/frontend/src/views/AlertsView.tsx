import { useI18n } from "../i18n";
import { DASH } from "../lib/fieldfmt";
import { fmtDateTime, fmtDuration } from "../lib/format";
import { alertLabel, rangeLabel } from "../lib/labels";
import { useApi, useTime } from "../lib/time";
import { NoDataNote, SourceTag } from "../components/ChartParts";
import { ServiceNotices, type StatusResp } from "../components/StatusParts";
import { EmptyState, ErrorState, Mono, Panel, Sep, Skeleton, StatusBadge, SCROLL_FOCUS, scrollable } from "../components/ui";

interface HistoryItem { name: string; severity: string; vm: string; subject: string; start: number; end: number | null; folded: boolean }
interface HistoryResp { available: boolean; items: HistoryItem[]; window_s: number; source?: string; no_data_before?: number | null; ts: number }

function tone(severity: string): "critical" | "warning" | "neutral" {
  return severity === "critical" ? "critical" : severity === "warning" ? "warning" : "neutral";
}

export function AlertsView() {
  const { t, locale } = useI18n();
  const status = useApi<StatusResp>("/api/status");
  const { range } = useTime();
  const history = useApi<HistoryResp>("/api/alerts/history", { range });
  const h = history.data;
  return (
    <div className="grid gap-4 xl:grid-cols-[400px_minmax(0,1fr)]">
      <div className="xl:sticky xl:top-20 xl:self-start">
        <ServiceNotices data={status.data} />
      </div>
      <Panel title={t("alerts_page.history_title")}
        meta={<>{rangeLabel(t, range)}{h?.source && <><Sep /><SourceTag source={h.source} /></>}</>}>
        {h?.no_data_before ? <NoDataNote before={h.no_data_before} /> : null}
        {history.error ? (
          <ErrorState error={history.error} onRetry={history.reload} />
        ) : !h ? (
          <Skeleton lines={6} />
        ) : !h.available ? (
          <EmptyState title={t("alerts.unavailable")} />
        ) : h.items.length === 0 ? (
          <EmptyState title={t("alerts_page.history_empty")} />
        ) : (
          <div {...scrollable(t("a11y.scroll_table"))} className={`overflow-x-auto ${SCROLL_FOCUS}`}>
            <table className="w-full border-collapse text-sm">
              <caption className="sr-only">{t("alerts_page.history_title")}</caption>
              <thead>
                <tr className="border-b border-line-strong text-left text-xs uppercase tracking-[0.06em] text-ink-2">
                  <th scope="col" className="py-2 pr-4 font-semibold">{t("alerts_page.col_alert")}</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">{t("alerts_page.col_where")}</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">{t("alerts_page.col_from")}</th>
                  <th scope="col" className="py-2 pr-4 text-right font-semibold">{t("alerts_page.col_duration")}</th>
                </tr>
              </thead>
              <tbody>
                {h.items.map((item) => (
                  <tr key={`${item.name}-${item.vm}-${item.start}`} className={`border-b border-line align-top ${item.folded ? "text-muted" : ""}`}>
                    <th scope="row" className="py-2.5 pr-4 text-left font-normal">
                      <span className="flex flex-wrap items-center gap-2">
                        <StatusBadge status={item.folded ? "neutral" : tone(item.severity)} label={alertLabel(t, item.name)} />
                        {item.end === null && <span className="text-xs font-semibold text-critical">{t("alerts_page.ongoing")}</span>}
                      </span>
                      {item.folded && <span className="mt-1 block text-xs">{t("alerts_page.folded")}</span>}
                    </th>
                    <td className="py-2.5 pr-4">{item.vm ? <Mono>{item.vm}</Mono> : DASH}</td>
                    <td className="num py-2.5 pr-4">{fmtDateTime(locale, item.start)}</td>
                    <td className="num py-2.5 pr-4 text-right">{fmtDuration(t, locale, (item.end ?? h.ts) - item.start)}</td>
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
