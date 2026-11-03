import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { prefs } from "./prefs";

export type ThemeMode = "system" | "light" | "dark";
interface ThemeCtx {
  mode: ThemeMode;
  setMode: (m: ThemeMode) => void;

  version: number;
}
const Ctx = createContext<ThemeCtx | null>(null);

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [mode, setModeState] = useState<ThemeMode>(() => {
    const v = prefs.get("theme");
    return v === "light" || v === "dark" ? v : "system";
  });
  const [version, setVersion] = useState(0);

  useEffect(() => {
    const root = document.documentElement;
    if (mode === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", mode);
    setVersion((v) => v + 1);
  }, [mode]);

  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const on = () => setVersion((v) => v + 1);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);

  const setMode = useCallback((m: ThemeMode) => {
    setModeState(m);
    prefs.set("theme", m);
  }, []);
  const value = useMemo(() => ({ mode, setMode, version }), [mode, setMode, version]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useTheme(): ThemeCtx {
  const v = useContext(Ctx);
  if (!v) throw new Error("ThemeProvider missing");
  return v;
}

export function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function seriesVar(index: number): string {
  return `--s${(index % 8) + 1}`;
}

export const ARCH_DASH: Record<string, number[]> = {
  edge: [],
  fog: [7, 4],
  cloud: [2, 3],
};
