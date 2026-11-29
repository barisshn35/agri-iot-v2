import { useId, type ReactNode } from "react";
import { useI18n } from "../i18n";
import type { ApiError } from "../lib/api";

const paths: Record<string, ReactNode> = {
  server: (<><rect x="3.5" y="4" width="17" height="6.5" rx="1.5" /><rect x="3.5" y="13.5" width="17" height="6.5" rx="1.5" /><path d="M7 7.25h.01M7 16.75h.01" /></>),
  leaf: (<><path d="M12 21v-9" /><path d="M12 12c0-4.4 3.1-7.5 8-7.5 0 5-3.1 8.2-8 7.5Z" /><path d="M12 15c0-3.2-2.6-5.6-6.5-5.6 0 4 2.6 6.2 6.5 5.6Z" /></>),
  flask: (<><path d="M9.5 3.5h5M10.5 3.5v5.2L5.2 18.2A1.6 1.6 0 0 0 6.6 20.5h10.8a1.6 1.6 0 0 0 1.4-2.3l-5.3-9.5V3.5" /><path d="M7.6 14.5h8.8" /></>),
  inbox: (<><path d="M3.5 13.5 6 5.5h12l2.5 8v5a1.5 1.5 0 0 1-1.5 1.5H5a1.5 1.5 0 0 1-1.5-1.5v-5Z" /><path d="M3.5 13.5h5l1.2 2.2h4.6l1.2-2.2h5" /></>),
  check: <path d="m5 12.5 4.2 4.2L19 7" />,
  x: <path d="M6.5 6.5l11 11M17.5 6.5l-11 11" />,
  clock: (<><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5V12l3 2" /></>),
  alert: (<><path d="M12 4 2.8 19.5h18.4L12 4Z" /><path d="M12 10v4.2M12 17h.01" /></>),
  refresh: (<><path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3" /><path d="M19.5 4.5v4h-4" /></>),
  download: (<><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5" /><path d="M5 19.5h14" /></>),
  more: (<><circle cx="5.5" cy="12" r="1.4" /><circle cx="12" cy="12" r="1.4" /><circle cx="18.5" cy="12" r="1.4" /></>),
  logout: (<><path d="M14 4.5H6.5A1.5 1.5 0 0 0 5 6v12a1.5 1.5 0 0 0 1.5 1.5H14" /><path d="M10.5 12h9M16.5 8.5 20 12l-3.5 3.5" /></>),
  sun: (<><circle cx="12" cy="12" r="4" /><path d="M12 2.8v2M12 19.2v2M2.8 12h2M19.2 12h2M5.5 5.5l1.4 1.4M17.1 17.1l1.4 1.4M5.5 18.5l1.4-1.4M17.1 6.9l1.4-1.4" /></>),
  moon: <path d="M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10Z" />,
  monitor: (<><rect x="3" y="4.5" width="18" height="12" rx="1.5" /><path d="M9 20h6M12 16.5V20" /></>),
  globe: (<><circle cx="12" cy="12" r="8.5" /><path d="M3.5 12h17M12 3.5c2.5 2.5 3.5 5.3 3.5 8.5s-1 6-3.5 8.5c-2.5-2.5-3.5-5.3-3.5-8.5s1-6 3.5-8.5Z" /></>),
  wifiOff: (<><path d="M3 3l18 18" /><path d="M8.5 16.2a5 5 0 0 1 7 0M5 12.7a10 10 0 0 1 4.2-2.4M19 12.7a10 10 0 0 0-3-2M12 19.5h.01" /></>),
  drop: <path d="M12 3.5s6 6.4 6 10.6a6 6 0 0 1-12 0C6 9.9 12 3.5 12 3.5Z" />,
};

export function Icon({ name, size = 18, className = "" }: { name: keyof typeof paths; size?: number; className?: string }) {
  return (
    <svg
      width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className={className}
    >
      {paths[name]}
    </svg>
  );
}
export type IconName = keyof typeof paths;

export function Panel({
  title, meta, actions, children, id, className = "",
}: { title: ReactNode; meta?: ReactNode; actions?: ReactNode; children: ReactNode; id?: string; className?: string }) {
  const hid = useId();
  return (
    <section aria-labelledby={hid} id={id} className={`rounded-xl border border-line bg-surface p-4 sm:p-5 ${className}`}>
      <div className="mb-4 flex flex-wrap items-start justify-between gap-x-4 gap-y-3">
        <div className="min-w-0">
          <h2 id={hid} className="text-lg font-semibold leading-snug text-ink wrap-anywhere">{title}</h2>
          {meta && <div className="mt-0.5 text-sm text-muted">{meta}</div>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

export function Segmented<V extends string>({
  label, value, options, onChange, hideLabel = false,
}: {
  label: string;
  value: V;
  options: { value: V; label: string }[];
  onChange: (v: V) => void;
  hideLabel?: boolean;
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex min-w-0 flex-wrap items-center gap-2">
      {!hideLabel && <span className="text-sm text-ink-2">{label}</span>}
      <div className="flex flex-wrap gap-1 rounded-lg bg-surface-2 p-1">
        {options.map((o) => {
          const active = o.value === value;
          return (
            <button
              key={o.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onChange(o.value)}
              onKeyDown={(e) => {
                const i = options.findIndex((x) => x.value === value);
                if (e.key === "ArrowRight" || e.key === "ArrowDown") {
                  e.preventDefault();
                  onChange(options[(i + 1) % options.length].value);
                } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
                  e.preventDefault();
                  onChange(options[(i - 1 + options.length) % options.length].value);
                }
              }}
              tabIndex={active ? 0 : -1}
              className={`min-h-9 rounded-md px-3 text-sm transition-colors duration-150 ${
                active ? "bg-ink font-semibold text-on-accent" : "text-ink-2 hover:bg-surface-3 hover:text-ink"
              }`}
            >
              {o.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

export function SelectField<V extends string>({
  label, value, options, onChange, icon,
}: {
  label: string;
  value: V;
  options: { value: V; label: string }[];
  onChange: (v: V) => void;
  icon?: IconName;
}) {
  const id = useId();
  return (
    <div className="flex min-w-0 items-center gap-2">
      <label htmlFor={id} className="flex shrink-0 items-center gap-1.5 text-sm text-ink-2">
        {icon && <Icon name={icon} size={16} />}
        {label}
      </label>
      <select
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value as V)}
        className="min-h-9 min-w-0 rounded-md border border-line-strong bg-surface px-2 text-sm text-ink hover:bg-surface-2"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  );
}

export function Button({
  children, onClick, variant = "secondary", icon, type = "button", disabled, ariaLabel, href, download,
}: {
  children?: ReactNode;
  onClick?: () => void;
  variant?: "primary" | "secondary" | "ghost";
  icon?: IconName;
  type?: "button" | "submit";
  disabled?: boolean;
  ariaLabel?: string;
  href?: string;
  download?: boolean;
}) {
  const cls = {
    primary: "bg-accent text-on-accent hover:bg-accent-hover",
    secondary: "border border-line-strong bg-surface text-ink hover:bg-surface-2",
    ghost: "text-ink-2 hover:bg-surface-2 hover:text-ink",
  }[variant];
  const base = `inline-flex min-h-9 items-center justify-center gap-1.5 rounded-md px-3 text-sm transition-colors duration-150 active:scale-[0.98] disabled:opacity-50 ${cls}`;
  if (href) {
    return (
      <a href={href} className={base} aria-label={ariaLabel} download={download || undefined}>
        {icon && <Icon name={icon} size={16} />}
        {children}
      </a>
    );
  }
  return (
    <button type={type} onClick={onClick} disabled={disabled} aria-label={ariaLabel} className={base}>
      {icon && <Icon name={icon} size={16} />}
      {children}
    </button>
  );
}

export type Status = "good" | "warning" | "critical" | "neutral";
const statusIcon: Record<Status, IconName> = { good: "check", warning: "clock", critical: "x", neutral: "clock" };
const statusCls: Record<Status, string> = {
  good: "bg-good-soft",
  warning: "bg-warning-soft",
  critical: "bg-critical-soft",
  neutral: "bg-surface-2",
};
const statusIconCls: Record<Status, string> = {
  good: "text-good",
  warning: "text-warning",
  critical: "text-critical",
  neutral: "text-muted",
};

export function StatusBadge({ status, label, icon }: { status: Status; label: string; icon?: IconName }) {
  return (
    <span className={`inline-flex max-w-full items-center gap-1 rounded-full px-2 py-0.5 text-sm text-ink ${statusCls[status]}`}>
      <Icon name={icon ?? statusIcon[status]} size={14} className={`shrink-0 ${statusIconCls[status]}`} />
      <span className="min-w-0 wrap-anywhere">{label}</span>
    </span>
  );
}

export function Meter({ value, label }: { value: number | null; label: string }) {
  const v = value === null ? 0 : Math.max(0, Math.min(100, value));
  const tone = v >= 90 ? "var(--critical)" : v >= 75 ? "var(--warning)" : "var(--accent)";
  return (
    <div className="flex items-center gap-2">
      <div
        className="h-1.5 w-16 shrink-0 overflow-hidden rounded-full bg-surface-3"
        {...meterProps(value, label)}
      >
        <div className="h-full rounded-full" style={{ width: `${v}%`, background: tone }} />
      </div>
    </div>
  );
}

export function meterProps(value: number | null, label: string) {
  return value === null
    ? { "aria-hidden": true as const }
    : { role: "meter", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": Math.round(Math.max(0, Math.min(100, value))), "aria-label": label };
}

export function scrollable(label: string) {
  return { role: "region", "aria-label": label, tabIndex: 0 };
}

export const SCROLL_FOCUS = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent";

export function Skeleton({ height = 200, lines }: { height?: number; lines?: number }) {
  const { t } = useI18n();
  if (lines) {
    return (
      <div role="status" aria-live="polite" className="space-y-2">
        <span className="sr-only">{t("state.loading")}</span>
        {Array.from({ length: lines }, (_, i) => (
          <div key={i} className="skeleton h-9" />
        ))}
      </div>
    );
  }
  return (
    <div role="status" aria-live="polite" className="skeleton" style={{ height }}>
      <span className="sr-only">{t("state.loading")}</span>
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div role="status" className="rounded-lg bg-surface-2 px-4 py-8 text-center">
      <p className="text-ink">{title}</p>
      {hint && <p className="mx-auto mt-1 max-w-prose text-sm text-ink-2">{hint}</p>}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  const { t } = useI18n();
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg bg-critical-soft px-4 py-3">
      <Icon name="alert" className="shrink-0 text-critical" />
      <div className="min-w-0 flex-1">
        <p className="text-ink">{t("state.error_title")}</p>
        <p className="text-sm text-ink-2 wrap-anywhere">{t(errorKey(error.code))}</p>
      </div>
      {onRetry && (
        <Button onClick={onRetry} icon="refresh">
          {t("action.retry")}
        </Button>
      )}
    </div>
  );
}

const ERROR_KEYS: Record<string, string> = {
  invalid_credentials: "errors.invalid_credentials",
  locked: "errors.locked",
  missing_credentials: "errors.missing_credentials",
  network_error: "errors.network_error",
  prometheus_unavailable: "errors.prometheus_unavailable",
  prometheus_error: "errors.prometheus_error",
  unauthorized: "errors.unauthorized",
  invalid_range: "errors.invalid_range",
  invalid_metric: "errors.invalid_metric",
  invalid_arch: "errors.invalid_arch",
  invalid_device: "errors.invalid_device",
  frontend_not_built: "errors.frontend_not_built",
  not_found: "errors.not_found",
  invalid_request: "errors.invalid_request",
};
export function errorKey(code: string): string {
  return ERROR_KEYS[code] ?? "errors.generic";
}

export function Sep() {
  return <span aria-hidden="true" className="sep" />;
}

export function Mono({ children }: { children: ReactNode }) {
  return <span className="font-mono text-mono wrap-anywhere">{children}</span>;
}
