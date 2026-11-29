import { useI18n, LANGS, type Lang } from "../i18n";
import { fmtTime, timeZoneLabel } from "../lib/format";
import { rangeLabel, refreshLabel } from "../lib/labels";
import { useTheme, type ThemeMode } from "../lib/theme";
import { RANGES, REFRESHES, refreshAllowed, useTime, type RangeKey, type RefreshKey } from "../lib/time";
import { Button, Icon, SelectField, Sep, type IconName } from "./ui";

const LANG_NAME: Record<Lang, string> = { tr: "lang.tr", en: "lang.en" };
const LANG_SHORT: Record<Lang, string> = { tr: "lang.tr_short", en: "lang.en_short" };

const GROUP = { light: "bg-surface-2", bar: "bg-white/10" };
const ON = { light: "bg-surface font-semibold text-ink ring-1 ring-line-strong", bar: "bg-bar-ink font-semibold text-bar" };
const OFF = { light: "text-ink-2 hover:text-ink", bar: "text-bar-ink-2 hover:text-bar-ink" };

export function LangSwitch({ onBar = false }: { onBar?: boolean }) {
  const { lang, setLang, t } = useI18n();
  const tone = onBar ? "bar" : "light";
  return (
    <div role="group" aria-label={t("lang.label")} className={`flex rounded-lg p-0.5 ${GROUP[tone]}`}>
      {LANGS.map((l) => (
        <button
          key={l}
          type="button"
          lang={l}
          aria-pressed={lang === l}
          aria-label={`${t(LANG_SHORT[l])}, ${t(LANG_NAME[l])}`}
          title={t(LANG_NAME[l])}
          onClick={() => setLang(l)}
          className={`min-h-9 min-w-10 rounded-md px-2 text-sm transition-colors duration-150 ${
            lang === l ? ON[tone] : OFF[tone]
          }`}
        >
          {t(LANG_SHORT[l])}
        </button>
      ))}
    </div>
  );
}

const THEMES: { mode: ThemeMode; icon: IconName; key: string }[] = [
  { mode: "system", icon: "monitor", key: "theme.system" },
  { mode: "light", icon: "sun", key: "theme.light" },
  { mode: "dark", icon: "moon", key: "theme.dark" },
];

export function ThemeSwitch({ onBar = false }: { onBar?: boolean }) {
  const { mode, setMode } = useTheme();
  const { t } = useI18n();
  const tone = onBar ? "bar" : "light";
  return (
    <div role="group" aria-label={t("theme.label")} className={`flex rounded-lg p-0.5 ${GROUP[tone]}`}>
      {THEMES.map((o) => (
        <button
          key={o.mode}
          type="button"
          aria-pressed={mode === o.mode}
          aria-label={t(o.key)}
          title={t(o.key)}
          onClick={() => setMode(o.mode)}
          className={`flex min-h-9 min-w-9 items-center justify-center rounded-md transition-colors duration-150 ${
            mode === o.mode ? ON[tone] : OFF[tone]
          }`}
        >
          <Icon name={o.icon} size={16} />
        </button>
      ))}
    </div>
  );
}

export function TimeControls() {
  const { t, locale } = useI18n();
  const { range, refresh, setRange, setRefresh, refreshNow, lastUpdated } = useTime();
  const tz = timeZoneLabel();
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <SelectField<RangeKey>
        label={t("time.range")}
        icon="clock"
        value={range}
        onChange={setRange}
        options={RANGES.map((r) => ({ value: r, label: rangeLabel(t, r) }))}
      />
      <SelectField<RefreshKey>
        label={t("time.refresh")}
        icon="refresh"
        value={refresh}
        onChange={setRefresh}
        options={REFRESHES.filter((r) => refreshAllowed(range, r)).map((r) => ({ value: r, label: refreshLabel(t, r) }))}
      />
      <Button onClick={refreshNow} icon="refresh" ariaLabel={t("time.refresh_now")}>
        <span className="hidden sm:inline">{t("time.refresh_now")}</span>
      </Button>
      <p className="flex min-w-0 items-center gap-1.5 text-sm text-muted">
        <Icon name="globe" size={15} className="shrink-0" />
        <span className="wrap-anywhere">
          {t("time.timezone", { tz: tz.name, offset: tz.offset })}
          {lastUpdated !== null && (
            <>
              <Sep />
              <span className="num">{t("time.updated", { time: fmtTime(locale, lastUpdated) })}</span>
            </>
          )}
        </span>
      </p>
    </div>
  );
}
