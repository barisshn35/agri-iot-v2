import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useI18n } from "../i18n";
import { ApiError, apiPost } from "../lib/api";
import { fmtInt } from "../lib/format";
import { LangSwitch, ThemeSwitch } from "../components/Controls";
import { LeafMark } from "../components/LeafMark";
import { Icon, errorKey } from "../components/ui";

export function LoginView() {
  const { t, locale } = useI18n();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ code: string; until?: number } | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const errId = useId();
  const userId = useId();
  const passId = useId();
  const errRef = useRef<HTMLDivElement>(null);

  const remaining = error?.until ? Math.max(0, Math.ceil((error.until - now) / 1000)) : 0;
  const locked = error?.code === "locked" && remaining > 0;

  useEffect(() => {
    if (!error?.until) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [error]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!username || !password) {
      setError({ code: "missing_credentials" });
      return;
    }
    setBusy(true);
    try {
      await apiPost("/login", { username, password });
      window.location.replace("/");
    } catch (err) {
      const ex = err instanceof ApiError ? err : new ApiError(0, "network_error");
      const retry = typeof ex.extra.retry_after === "number" ? ex.extra.retry_after : undefined;
      setNow(Date.now());
      setError({ code: ex.code, until: retry ? Date.now() + retry * 1000 : undefined });
      setPassword("");
      window.setTimeout(() => errRef.current?.focus(), 0);
    } finally {
      setBusy(false);
    }
  }

  const message =
    error?.code === "locked"
      ? remaining > 0
        ? t("errors.locked_countdown", { seconds: fmtInt(locale, remaining) })
        : t("errors.locked_over")
      : error
        ? t(errorKey(error.code))
        : null;

  return (
    <div className="flex min-h-dvh flex-col bg-ground">
      <header className="flex flex-wrap items-center justify-between gap-3 bg-bar px-4 py-2 text-bar-ink sm:px-6">
        <span className="flex min-h-10 items-center gap-2.5 font-extrabold tracking-tight">
          <LeafMark size={28} onBar />
          <span className="text-[17px]">{t("app.title")}</span>
        </span>
        <div className="flex items-center gap-2">
          <LangSwitch onBar />
          <ThemeSwitch onBar />
        </div>
      </header>

      <main className="mx-auto grid w-full max-w-5xl flex-1 items-center gap-10 px-4 pb-16 pt-10 lg:grid-cols-[minmax(0,1fr)_380px]">
        <div aria-hidden="true" className="hidden lg:block">
          <LeafMark size={220} />
          <p className="mt-8 max-w-md text-xl font-semibold text-ink">{t("app.title")}</p>
          <p className="mt-2 max-w-md text-lg text-ink-2">{t("login.tagline")}</p>
        </div>
        <div className="w-full rounded-xl border border-line bg-surface p-6 shadow-[0_16px_40px_-24px_rgba(0,0,0,0.35)]">
          <h1 className="text-3xl font-extrabold tracking-tight text-ink">{t("login.title")}</h1>
          <p className="mt-2 text-ink-2">{t("login.subtitle")}</p>

          <form onSubmit={submit} noValidate className="mt-8 space-y-5" aria-describedby={message ? errId : undefined}>
            {message && (
              <div
                id={errId}
                ref={errRef}
                tabIndex={-1}
                role="alert"
                className="flex items-start gap-2 rounded-lg bg-critical-soft px-3 py-2.5 text-sm text-ink"
              >
                <Icon name={error?.code === "locked" ? "clock" : "alert"} size={18} className="mt-0.5 shrink-0 text-critical" />
                <span className="wrap-anywhere num">{message}</span>
              </div>
            )}
            <div>
              <label htmlFor={userId} className="mb-1.5 block text-sm font-medium text-ink">{t("login.username")}</label>
              <input
                id={userId}
                name="username"
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                aria-invalid={error?.code === "invalid_credentials" || undefined}
                aria-describedby={message ? errId : undefined}
                className="block min-h-11 w-full rounded-md border border-line-strong bg-surface px-3 text-ink"
                required
                maxLength={64}
              />
            </div>
            <div>
              <label htmlFor={passId} className="mb-1.5 block text-sm font-medium text-ink">{t("login.password")}</label>
              <div className="relative">
                <input
                  id={passId}
                  name="password"
                  type={show ? "text" : "password"}
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  aria-invalid={error?.code === "invalid_credentials" || undefined}
                  aria-describedby={message ? errId : undefined}
                  className="block min-h-11 w-full rounded-md border border-line-strong bg-surface py-2 pl-3 pr-24 text-ink"
                  required
                  maxLength={1024}
                />
                <button
                  type="button"
                  onClick={() => setShow((s) => !s)}
                  aria-pressed={show}
                  className="absolute inset-y-1 right-1 rounded px-2 text-sm text-ink-2 hover:bg-surface-2 hover:text-ink"
                >
                  {show ? t("login.hide_password") : t("login.show_password")}
                </button>
              </div>
            </div>
            <button
              type="submit"
              disabled={busy || locked}
              className="flex min-h-11 w-full items-center justify-center rounded-md bg-accent px-4 font-bold text-on-accent transition-colors duration-150 hover:bg-accent-hover active:scale-[0.99] disabled:opacity-60"
            >
              {busy ? t("login.submitting") : t("login.submit")}
            </button>
          </form>
        </div>
      </main>
    </div>
  );
}
