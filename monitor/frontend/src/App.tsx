import { useEffect, useState, type ReactNode } from "react";
import { useI18n } from "./i18n";
import { apiGet, apiPost } from "./lib/api";
import { hashRoute, screenshotMode } from "./lib/hashparams";
import { LangSwitch, ThemeSwitch, TimeControls } from "./components/Controls";
import { Icon, type IconName } from "./components/ui";
import { LeafMark } from "./components/LeafMark";
import { OverviewView } from "./views/OverviewView";
import { ResourcesView } from "./views/ResourcesView";
import { LiveRunView } from "./views/LiveRunView";
import { CampaignView } from "./views/CampaignView";
import { ComparisonView } from "./views/ComparisonView";
import { VmsView } from "./views/VmsView";
import { NetworkView } from "./views/NetworkView";
import { AlertsView } from "./views/AlertsView";
import { FieldView } from "./views/FieldView";
import { LoginView } from "./views/LoginView";

type Route = "overview" | "resources" | "live" | "field" | "infra" | "network" | "alerts" | "campaign" | "compare";
const ROUTES: { id: Route; icon: IconName; key: string; titleKey: string; shortKey?: string }[] = [
  { id: "overview", icon: "globe", key: "nav.overview", titleKey: "page.overview" },
  { id: "resources", icon: "monitor", key: "nav.resources", titleKey: "page.resources" },
  { id: "live", icon: "clock", key: "nav.live", titleKey: "page.live" },
  { id: "field", icon: "leaf", key: "nav.field", titleKey: "page.field" },
  { id: "infra", icon: "server", key: "nav.infra", titleKey: "page.infra" },
  { id: "network", icon: "refresh", key: "nav.network", titleKey: "page.network" },
  { id: "alerts", icon: "alert", key: "nav.alerts", titleKey: "page.alerts" },
  { id: "campaign", icon: "flask", key: "nav.campaign", titleKey: "page.campaign" },
  { id: "compare", icon: "inbox", key: "nav.compare", titleKey: "page.compare", shortKey: "nav.compare_short" },
];

function readRoute(): Route {
  const h = hashRoute(window.location.hash);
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
  const [shot, setShot] = useState(screenshotMode);

  useEffect(() => {
    const on = () => {
      setRoute(readRoute());
      setShot(screenshotMode());
    };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  useEffect(() => {
    apiGet<{ username: string }>("/api/me").then((m) => setUser(m.username)).catch(() => undefined);
  }, []);

  useEffect(() => {
    document.documentElement.classList.toggle("screenshot", shot);
  }, [shot]);

  const current = ROUTES.find((r) => r.id === route)!;

  async function logout() {
    try {
      await apiPost("/logout", {});
    } finally {
      window.location.replace("/login");
    }
  }

  return (
    <div className={`min-h-dvh bg-ground ${shot ? "" : "pb-20 md:pb-0"}`}>
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
        {t("nav.skip")}
      </a>
      <header className={`bg-bar text-bar-ink ${shot ? "hidden" : ""}`}>
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center gap-x-8 gap-y-2 px-4 sm:px-6">
          <a href="#/overview" className="flex min-h-14 items-center gap-2.5 font-extrabold tracking-tight text-bar-ink">
            <LeafMark size={28} onBar />
            <span className="whitespace-nowrap text-[17px]">{t("app.title")}</span>
          </a>
          <nav aria-label={t("nav.label")} className="hidden self-stretch md:flex">
            <ul className="flex items-stretch gap-1">
              {ROUTES.map((r) => (
                <NavLink key={r.id} route={r} active={r.id === route}>{t(r.key)}</NavLink>
              ))}
            </ul>
          </nav>
          <div className="ml-auto flex flex-wrap items-center gap-2 py-2">
            <LangSwitch onBar />
            <ThemeSwitch onBar />
            {user && <span className="hidden text-sm text-bar-ink-2 2xl:inline">{t("nav.signed_in_as", { user })}</span>}
            <button
              type="button"
              onClick={logout}
              className="flex min-h-9 min-w-9 items-center justify-center gap-1.5 rounded-md px-2 text-sm text-bar-ink-2 hover:bg-white/10 hover:text-bar-ink"
              aria-label={t("nav.logout")}
              title={t("nav.logout")}
            >
              <Icon name="logout" size={16} />
              <span className="hidden sm:inline">{t("nav.logout")}</span>
            </button>
          </div>
        </div>
      </header>

      <div className={`sticky top-0 z-20 border-b border-line bg-ground/95 ${shot ? "hidden" : ""}`}>
        <div className="mx-auto max-w-[1440px] px-4 py-2.5 sm:px-6">
          <TimeControls />
        </div>
      </div>

      <main id="main" className="mx-auto max-w-[1440px] px-4 py-5 sm:px-6">
        <h1 className="mb-4 text-3xl font-extrabold tracking-tight text-ink sm:text-[2.1rem]">{t(current.titleKey)}</h1>
        {route === "overview" && <OverviewView />}
        {route === "resources" && <ResourcesView />}
        {route === "live" && <LiveRunView />}
        {route === "campaign" && <CampaignView />}
        {route === "compare" && <ComparisonView />}
        {route === "field" && <FieldView />}
        {route === "infra" && <VmsView />}
        {route === "network" && <NetworkView />}
        {route === "alerts" && <AlertsView />}
      </main>

      <nav aria-label={t("nav.label")} className={`fixed inset-x-0 bottom-0 z-30 border-t border-line bg-surface md:hidden ${shot ? "!hidden" : ""}`}>
        <ul className="flex overflow-x-auto">
          {ROUTES.map((r) => {
            const active = r.id === route;
            return (
              <li key={r.id}>
                <a
                  href={`#/${r.id}`}
                  aria-current={active ? "page" : undefined}
                  className={`flex min-h-14 min-w-[4.5rem] flex-col items-center justify-center gap-0.5 px-1 text-center text-[11px] leading-tight ${
                    active ? "font-bold text-ink" : "text-ink-2"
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
    <li className="flex">
      <a
        href={`#/${route.id}`}
        aria-current={active ? "page" : undefined}
        className={`flex items-center gap-1.5 whitespace-nowrap border-b-[3px] px-3 pt-[3px] text-sm transition-colors duration-150 ${
          active ? "border-bar-ink font-bold text-bar-ink" : "border-transparent text-bar-ink-2 hover:text-bar-ink"
        }`}
      >
        <Icon name={route.icon} size={16} />
        {children}
      </a>
    </li>
  );
}
