import { useState } from "react";
import { useI18n } from "../i18n";
import { buildUrl } from "../lib/api";
import { fmtFixed, fmtInt } from "../lib/format";
import { archLabel, rangeLabel } from "../lib/labels";
import { prefs } from "../lib/prefs";
import { ARCH_DASH } from "../lib/theme";
import { useApi, useTime } from "../lib/time";
import { swatches } from "../components/ChartParts";
import { Button, EmptyState, ErrorState, Mono, Panel, Segmented, Skeleton } from "../components/ui";

interface Row { arch: string; profile: string; devices: number; n: number; mean: number; p50: number; p95: number; p99: number; min: number; max: number }
type Arch = "all" | "edge" | "fog" | "cloud";
const ARCHES: Arch[] = ["all", "edge", "fog", "cloud"];
const ARCH_VAR: Record<string, string> = { edge: "--arch-edge", fog: "--arch-fog", cloud: "--arch-cloud" };

export function ExperimentsView() {
  const { t, locale, lang } = useI18n();
  const { range } = useTime();
  const [arch, setArchState] = useState<Arch>(() => {
    const a = prefs.get("expArch");
    return (ARCHES as string[]).includes(a ?? "") ? (a as Arch) : "all";
  });
  const setArch = (a: Arch) => {
    setArchState(a);
    prefs.set("expArch", a);
  };
  const q = useApi<{ rows: Row[] }>("/api/latency", { range, arch: arch === "all" ? undefined : arch });
  const rows = q.data?.rows ?? [];
  const scaleMax = Math.max(1, ...rows.map((r) => r.p99 ?? 0));
  const ms = (v: number | null) => fmtFixed(locale, v, 1);

  return (
    <div className="space-y-5">
      <Panel
        title={t("exp.title")}
        meta={t("exp.meta", { range: rangeLabel(t, range) })}
        actions={
          <Button
            href={buildUrl("/api/export.csv", { range, arch: arch === "all" ? undefined : arch, lang })}
            icon="download"
            download
          >
            {t("export.latency")}
          </Button>
        }
      >
        <div className="mb-4">
          <Segmented<Arch>
            label={t("field.arch_filter")}
            value={arch}
            onChange={setArch}
            options={ARCHES.map((a) => ({ value: a, label: archLabel(t, a) }))}
          />
        </div>
        {q.error ? (
          <ErrorState error={q.error} onRetry={q.reload} />
        ) : !q.data ? (
          <Skeleton lines={5} />
        ) : rows.length === 0 ? (
          <EmptyState title={t("exp.empty")} hint={t("exp.empty_hint")} />
        ) : (
          <>
            <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
              <table className="w-full min-w-[760px] text-sm">
                <caption className="sr-only">{t("exp.title")}</caption>
                <thead>
                  <tr className="border-b border-line text-left text-ink-2">
                    <th scope="col" className="py-2 pr-3 font-medium">{t("field.arch")}</th>
                    <th scope="col" className="py-2 pr-3 font-medium">{t("exp.profile")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("exp.devices")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("exp.n")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("exp.mean")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("exp.p50")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("exp.p95")}</th>
                    <th scope="col" className="py-2 pr-3 text-right font-medium">{t("exp.p99")}</th>
                    <th scope="col" className="w-[22%] py-2 font-medium">{t("exp.spread")}</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={`${r.arch}-${r.profile}-${r.devices}`} className="border-b border-line last:border-0">
                      <th scope="row" className="py-2.5 pr-3 text-left font-medium">
                        <span className="flex items-center gap-2">
                          {swatches.line(ARCH_VAR[r.arch] ?? "--ink-2", ARCH_DASH[r.arch])}
                          {archLabel(t, r.arch)}
                        </span>
                      </th>
                      <td className="py-2.5 pr-3"><Mono>{r.profile}</Mono></td>
                      <td className="num py-2.5 pr-3 text-right">{fmtInt(locale, r.devices)}</td>
                      <td className="num py-2.5 pr-3 text-right">{fmtInt(locale, r.n)}</td>
                      <td className="num py-2.5 pr-3 text-right">{ms(r.mean)}</td>
                      <td className="num py-2.5 pr-3 text-right font-medium">{ms(r.p50)}</td>
                      <td className="num py-2.5 pr-3 text-right">{ms(r.p95)}</td>
                      <td className="num py-2.5 pr-3 text-right">{ms(r.p99)}</td>
                      <td className="py-2.5">
                        <SpreadBar row={r} max={scaleMax} label={t("exp.spread_aria", { p50: ms(r.p50), p95: ms(r.p95), p99: ms(r.p99) })} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </Panel>
    </div>
  );
}

function SpreadBar({ row, max, label }: { row: Row; max: number; label: string }) {
  const x = (v: number) => `${Math.max(0, Math.min(100, (v / max) * 100))}%`;
  const color = `var(${ARCH_VAR[row.arch] ?? "--ink-2"})`;
  return (
    <div className="relative h-4 w-full min-w-[120px]" role="img" aria-label={label}>
      <div className="absolute top-1/2 h-px w-full -translate-y-1/2 bg-line" />
      <div className="absolute top-1/2 h-0.5 -translate-y-1/2" style={{ left: x(row.p95), width: `calc(${x(row.p99)} - ${x(row.p95)})`, background: color }} />
      <div className="absolute top-1/2 h-2 -translate-y-1/2 rounded-sm" style={{ left: x(row.p50), width: `calc(${x(row.p95)} - ${x(row.p50)} + 2px)`, background: color, opacity: 0.55 }} />
      <div className="absolute top-1/2 h-3 w-1 -translate-y-1/2 rounded-sm" style={{ left: x(row.p50), background: color }} />
    </div>
  );
}
