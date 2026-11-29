import { useI18n } from "../i18n";
import { phaseLabel } from "../lib/labels";
import { calendar, type BlockState } from "../lib/phases";

const STAGE_KEY = {
  idle: "calendar.stage_idle",
  prepare: "calendar.stage_prepare",
  run: "calendar.stage_run",
  collect: "calendar.stage_collect",
  unknown: "calendar.stage_unknown",
} as const;

const BLOCK_CLS: Record<BlockState, string> = {
  done: "bg-surface-3 text-ink-2",
  current: "bg-ink text-on-accent",
  next: "bg-surface text-ink-2 ring-1 ring-inset ring-line-strong",
  skipped: "bg-transparent text-ink-2 ring-1 ring-inset ring-dashed ring-line-strong",
};

function clock(seconds: number): string {
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

export function PhaseCalendar({ phase, outageS, startedAt, endsAt, now }: {
  phase: string; outageS: number | null; startedAt: number | null; endsAt: number | null; now: number;
}) {
  const { t } = useI18n();
  const c = calendar({ phase, outageS, startedAt, endsAt, now });
  return (
    <section aria-label={t("calendar.title")} className="grid gap-4 rounded-xl border border-line bg-surface p-4 lg:grid-cols-[180px_1fr_200px] lg:items-center">
      <div>
        <h2 className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{t("calendar.title")}</h2>
        <p className="mt-1 text-sm text-muted">{t(STAGE_KEY[c.stage])}</p>
      </div>
      <ol className="grid grid-cols-1 gap-1.5 sm:grid-cols-5">
        {c.blocks.map((b) => (
          <li key={b.phase} aria-current={b.state === "current" ? "step" : undefined}
            className={`relative flex min-h-10 min-w-0 flex-row items-center justify-between gap-2 overflow-hidden rounded-md px-3 py-2 sm:min-h-14 sm:flex-col sm:items-start sm:justify-center sm:gap-0 ${BLOCK_CLS[b.state]}`}>
            <span className="min-w-0 text-sm font-semibold wrap-anywhere">{phaseLabel(t, b.phase)}</span>
            <span className="text-xs">
              {b.state === "done" && t("calendar.done")}
              {b.state === "current" && t("calendar.now")}
              {b.state === "skipped" && t("calendar.no_outage")}
            </span>
            {b.state === "current" && c.progress !== null && (
              <span aria-hidden="true" className="absolute inset-x-0 bottom-0 h-1.5 bg-white/20">
                <span className="block h-full bg-l-wan-a" style={{ width: `${Math.round(c.progress * 100)}%` }} />
              </span>
            )}
          </li>
        ))}
      </ol>
      <div className="lg:text-right">
        {c.remaining !== null ? (
          <>
            <p className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-2">{t("calendar.remaining")}</p>
            <p className="num text-3xl font-extrabold leading-tight text-ink">{clock(c.remaining)}</p>
          </>
        ) : (
          <p className="text-sm text-muted">{c.stage === "idle" ? t("calendar.no_run") : t("calendar.no_time")}</p>
        )}
      </div>
    </section>
  );
}
