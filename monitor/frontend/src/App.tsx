import { useEffect, useState, type ReactNode } from "react";
import { useI18n } from "./i18n";
import { apiGet, apiPost } from "./lib/api";
import { useApi } from "./lib/time";
import { LangSwitch, ThemeSwitch, TimeControls } from "./components/Controls";
import { Icon, StatusBadge, type IconName } from "./components/ui";
import { OverviewView } from "./views/OverviewView";
import { LiveRunView } from "./views/LiveRunView";
import { CampaignView } from "./views/CampaignView";
import { ComparisonView } from "./views/ComparisonView";
import { VmsView } from "./views/VmsView";
import { FieldView } from "./views/FieldView";
import { ingestBadge, type IngestStatus } from "./views/IngestView";
import { LoginView } from "./views/LoginView";

type Route = "overview" | "live" | "campaign" | "compare" | "field" | "infra";
const ROUTES: { id: Route; icon: IconName; key: string; titleKey: string; shortKey?: string }[] = [
  { id: "overview", icon: "globe", key: "nav.overview", titleKey: "page.overview" },
  { id: "live", icon: "clock", key: "nav.live", titleKey: "page.live" },
  { id: "campaign", icon: "flask", key: "nav.campaign", titleKey: "page.campaign" },
  { id: "compare", icon: "inbox", key: "nav.compare", titleKey: "page.compare", shortKey: "nav.compare_short" },
  { id: "field", icon: "leaf", key: "nav.field", titleKey: "page.field" },
  { id: "infra", icon: "server", key: "nav.infra", titleKey: "page.infra" },
];

function readRoute(): Route {
  const h = window.location.hash.replace(/^#\/?/, "");
  return (ROUTES.find((r) => r.id === h)?.id ?? "overview") as Route;
}

export function App() {
  if (window.location.pathname === "/login") return <LoginView />;
  return <Dashboard />;
}

function Dashboard() {
  const { t } = useI18n();
  const [route, setRoute] = useState<Route>(readRoute);
  const [user, setUser] = useState<string | null>(null);

  useEffect(() => {
    const on = () => setRoute(readRoute());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  useEffect(() => {
    apiGet<{ username: string }>("/api/me").then((m) => setUser(m.username)).catch(() => undefined);
  }, []);

  const ingest = useApi<IngestStatus>("/api/ingest/status");
  const badge = ingestBadge(ingest.data);
  const current = ROUTES.find((r) => r.id === route)!;

  async function logout() {
    try {
      await apiPost("/logout", {});
    } finally {
      window.location.replace("/login");
    }
  }

  return (
    <div className="min-h-dvh bg-ground pb-20 md:pb-0">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
        {t("nav.skip")}
      </a>
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center gap-x-6 gap-y-2 px-4 py-2.5 sm:px-6">
          <a href="#/overview" className="flex min-h-11 items-center gap-2 font-semibold text-ink">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent text-on-accent">
              <Icon name="leaf" size={18} />
            </span>
            <span className="whitespace-nowrap">{t("app.title")}</span>
          </a>
          <nav aria-label={t("nav.label")} className="hidden md:block">
            <ul className="flex items-center gap-1">
              {ROUTES.map((r) => (
                <NavLink key={r.id} route={r} active={r.id === route}>{t(r.key)}</NavLink>
              ))}
            </ul>
          </nav>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <a href="#/infra" className="hidden rounded-full lg:inline-flex" aria-label={t("ingest.title")}>
              <StatusBadge status={badge.status} label={t(badge.key)} />
            </a>
            <LangSwitch />
            <ThemeSwitch />
            {user && <span className="hidden text-sm text-ink-2 xl:inline">{t("nav.signed_in_as", { user })}</span>}
            <button
              type="button"
              onClick={logout}
              className="flex min-h-9 min-w-9 items-center justify-center gap-1.5 rounded-md px-2 text-sm text-ink-2 hover:bg-surface-2 hover:text-ink"
              aria-label={t("nav.logout")}
              title={t("nav.logout")}
            >
              <Icon name="logout" size={16} />
              <span className="hidden sm:inline">{t("nav.logout")}</span>
            </button>
          </div>
        </div>
      </header>

      <div className="sticky top-0 z-20 border-b border-line bg-ground/95 backdrop-blur-none">
        <div className="mx-auto max-w-[1440px] px-4 py-2.5 sm:px-6">
          <TimeControls />
        </div>
      </div>

      <main id="main" className="mx-auto max-w-[1440px] px-4 py-5 sm:px-6">
        <h1 className="mb-5 text-2xl font-semibold tracking-tight text-ink sm:text-3xl">{t(current.titleKey)}</h1>
        {route === "overview" && <OverviewView />}
        {route === "live" && <LiveRunView />}
        {route === "campaign" && <CampaignView />}
        {route === "compare" && <ComparisonView />}
        {route === "field" && <FieldView />}
        {route === "infra" && <VmsView />}
      </main>

      <nav aria-label={t("nav.label")} className="fixed inset-x-0 bottom-0 z-30 border-t border-line bg-surface md:hidden">
        <ul className="grid grid-cols-6">
          {ROUTES.map((r) => {
            const active = r.id === route;
            return (
              <li key={r.id}>
                <a
                  href={`#/${r.id}`}
                  aria-current={active ? "page" : undefined}
                  className={`flex min-h-14 flex-col items-center justify-center gap-0.5 px-0.5 text-center text-[11px] leading-tight ${
                    active ? "font-semibold text-accent" : "text-ink-2"
                  }`}
                >
                  <Icon name={r.icon} size={20} />
                  <span className="wrap-anywhere">{t(r.shortKey ?? r.key)}</span>
                </a>
              </li>
            );
          })}
        </ul>
      </nav>
    </div>
  );
}

function NavLink({ route, active, children }: { route: (typeof ROUTES)[number]; active: boolean; children: ReactNode }) {
  return (
    <li>
      <a
        href={`#/${route.id}`}
        aria-current={active ? "page" : undefined}
        className={`flex min-h-9 items-center gap-1.5 whitespace-nowrap rounded-md px-3 text-sm transition-colors duration-150 ${
          active ? "bg-surface-2 font-medium text-ink" : "text-ink-2 hover:bg-surface-2 hover:text-ink"
        }`}
      >
        <Icon name={route.icon} size={16} />
        {children}
      </a>
    </li>
  );
}
