import { useI18n } from "../i18n";
import { fmtInt, fmtNum, fmtRate } from "../lib/format";
import { useApi } from "../lib/time";
import { EmptyState, ErrorState, Mono, Panel, Skeleton, SCROLL_FOCUS, scrollable } from "../components/ui";

interface ContainerRow { vm: string; name: string; cpu_cores: number | null; memory_bytes: number | null }
interface BrokerRow { vm: string; messages_in: number | null; messages_out: number | null; bytes_in: number | null; bytes_out: number | null; clients: number | null }

export function ContainersPanel() {
  const { t, locale } = useI18n();
  const q = useApi<{ containers: ContainerRow[] }>("/api/containers");
  return (
    <Panel title={t("infra.containers_title")} meta={t("infra.containers_meta")}>
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !q.data ? (
        <Skeleton lines={4} />
      ) : q.data.containers.length === 0 ? (
        <EmptyState title={t("infra.no_containers")} hint={t("infra.no_containers_hint")} />
      ) : (
        <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 max-h-96 overflow-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
          <table className="w-full min-w-[480px] text-sm">
            <caption className="sr-only">{t("infra.containers_title")}</caption>
            <thead>
              <tr className="border-b border-line text-left text-ink-2">
                <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.name")}</th>
                <th scope="col" className="py-2 pr-3 font-semibold">{t("infra.container")}</th>
                <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("infra.cpu_cores")}</th>
                <th scope="col" className="py-2 text-right font-semibold">{t("infra.memory_mb")}</th>
              </tr>
            </thead>
            <tbody>
              {q.data.containers.map((c) => (
                <tr key={`${c.vm}-${c.name}`} className="border-b border-line last:border-0">
                  <td className="py-2 pr-3"><Mono>{c.vm}</Mono></td>
                  <td className="py-2 pr-3"><Mono>{c.name}</Mono></td>
                  <td className="num py-2 pr-3 text-right">{fmtNum(locale, c.cpu_cores, 3)}</td>
                  <td className="num py-2 text-right">{c.memory_bytes === null ? "—" : fmtNum(locale, c.memory_bytes / 1048576, 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

export function BrokersPanel() {
  const { t, locale } = useI18n();
  const q = useApi<{ brokers: BrokerRow[] }>("/api/brokers");
  return (
    <Panel title={t("infra.brokers_title")} meta={t("infra.brokers_meta")}>
      {q.error ? (
        <ErrorState error={q.error} onRetry={q.reload} />
      ) : !q.data ? (
        <Skeleton lines={3} />
      ) : q.data.brokers.length === 0 ? (
        <EmptyState title={t("infra.no_brokers")} hint={t("infra.no_containers_hint")} />
      ) : (
        <div {...scrollable(t("a11y.scroll_table"))} className={`-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 ${SCROLL_FOCUS}`}>
          <table className="w-full min-w-[560px] text-sm">
            <caption className="sr-only">{t("infra.brokers_title")}</caption>
            <thead>
              <tr className="border-b border-line text-left text-ink-2">
                <th scope="col" className="py-2 pr-3 font-semibold">{t("vm.name")}</th>
                <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("infra.messages_in")}</th>
                <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("infra.messages_out")}</th>
                <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("infra.bytes_in")}</th>
                <th scope="col" className="py-2 pr-3 text-right font-semibold">{t("infra.bytes_out")}</th>
                <th scope="col" className="py-2 text-right font-semibold">{t("infra.clients")}</th>
              </tr>
            </thead>
            <tbody>
              {q.data.brokers.map((b) => (
                <tr key={b.vm} className="border-b border-line last:border-0">
                  <td className="py-2 pr-3"><Mono>{b.vm}</Mono></td>
                  <td className="num py-2 pr-3 text-right">{fmtNum(locale, b.messages_in, 1)}</td>
                  <td className="num py-2 pr-3 text-right">{fmtNum(locale, b.messages_out, 1)}</td>
                  <td className="num py-2 pr-3 text-right">{fmtRate(locale, t, b.bytes_in)}</td>
                  <td className="num py-2 pr-3 text-right">{fmtRate(locale, t, b.bytes_out)}</td>
                  <td className="num py-2 text-right">{fmtInt(locale, b.clients)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}
