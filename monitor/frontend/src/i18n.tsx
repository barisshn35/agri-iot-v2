import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import en from "@locales/en.json";
import tr from "@locales/tr.json";
import { prefs } from "./lib/prefs";

export type Lang = "tr" | "en";
type Dict = { [k: string]: string | Dict };
const DICTS: Record<Lang, Dict> = { en: en as Dict, tr: tr as Dict };
export const LANGS: Lang[] = ["tr", "en"];

function lookup(dict: Dict, key: string): string | undefined {
  let cur: string | Dict | undefined = dict;
  for (const part of key.split(".")) {
    if (cur === undefined || typeof cur === "string") return undefined;
    cur = cur[part];
  }
  return typeof cur === "string" ? cur : undefined;
}

const warned = new Set<string>();

export function translate(lang: Lang, key: string, params?: Record<string, string | number>): string {
  let text = lookup(DICTS[lang], key);
  if (text === undefined) {
    if (import.meta.env.DEV && !warned.has(lang + key)) {
      warned.add(lang + key);
      console.warn(`[i18n] missing key "${key}" for "${lang}", falling back to English`);
    }
    text = lookup(DICTS.en, key) ?? key;
  }
  if (params) {
    text = text.replace(/\{(\w+)\}/g, (m, name: string) => (name in params ? String(params[name]) : m));
  }
  return text;
}

export function detectLang(): Lang {
  const saved = prefs.get("lang");
  if (saved === "tr" || saved === "en") return saved;
  const nav = (typeof navigator !== "undefined" && (navigator.languages?.[0] || navigator.language)) || "en";
  return nav.toLowerCase().startsWith("tr") ? "tr" : "en";
}

export type T = (key: string, params?: Record<string, string | number>) => string;

interface I18n {
  lang: Lang;
  locale: string;
  setLang: (l: Lang) => void;
  t: T;
}

const Ctx = createContext<I18n | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>(detectLang);
  const setLang = useCallback((l: Lang) => {
    setLangState(l);
    prefs.set("lang", l);
  }, []);
  useEffect(() => {
    document.documentElement.lang = lang;
    document.title = translate(lang, "app.title");
  }, [lang]);
  const value = useMemo<I18n>(
    () => ({
      lang,
      locale: lang === "tr" ? "tr-TR" : "en-GB",
      setLang,
      t: (key, params) => translate(lang, key, params),
    }),
    [lang, setLang],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n(): I18n {
  const v = useContext(Ctx);
  if (!v) throw new Error("I18nProvider missing");
  return v;
}
