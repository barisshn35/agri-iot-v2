import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, apiGet, type Query } from "./api";
import { prefs } from "./prefs";

export const RANGES = ["5m", "15m", "30m", "1h", "3h", "6h", "12h", "24h", "2d", "7d", "30d", "90d", "365d"] as const;
export const LONG_RANGES: readonly string[] = ["30d", "90d", "365d"];
export const LONG_REFRESH_MIN_S = 300;
export const REFRESHES = ["off", "5s", "10s", "30s", "1m", "5m", "15m", "30m", "1h"] as const;
export type RangeKey = (typeof RANGES)[number];
export type RefreshKey = (typeof REFRESHES)[number];
const REFRESH_S: Record<RefreshKey, number> = {
  off: 0, "5s": 5, "10s": 10, "30s": 30, "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
};

interface TimeCtx {
  range: RangeKey;
  refresh: RefreshKey;
  tick: number;
  setRange: (r: RangeKey) => void;
  setRefresh: (r: RefreshKey) => void;
  refreshNow: () => void;
  lastUpdated: number | null;
  markUpdated: () => void;
}

const Ctx = createContext<TimeCtx | null>(null);

function initial<K extends string>(key: string, allowed: readonly K[], fallback: K): K {
  const v = prefs.get(key);
  return (allowed as readonly string[]).includes(v ?? "") ? (v as K) : fallback;
}

export function TimeProvider({ children }: { children: ReactNode }) {
  const [range, setRangeState] = useState<RangeKey>(() => initial("range", RANGES, "1h"));
  const [refresh, setRefreshState] = useState<RefreshKey>(() => initial("refresh", REFRESHES, "10s"));
  const [tick, setTick] = useState(0);
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);

  const setRange = useCallback((r: RangeKey) => {
    setRangeState(r);
    prefs.set("range", r);
  }, []);
  useEffect(() => {
    const s = REFRESH_S[refresh];
    if (LONG_RANGES.includes(range) && s !== 0 && s < LONG_REFRESH_MIN_S) {
      setRefreshState("5m");
      prefs.set("refresh", "5m");
    }
  }, [range, refresh]);
  const setRefresh = useCallback((r: RefreshKey) => {
    setRefreshState(r);
    prefs.set("refresh", r);
  }, []);
  const refreshNow = useCallback(() => setTick((x) => x + 1), []);
  const markUpdated = useCallback(() => setLastUpdated(Date.now() / 1000), []);

  useEffect(() => {
    const s = REFRESH_S[refresh];
    if (!s) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") setTick((x) => x + 1);
    }, s * 1000);
    return () => window.clearInterval(id);
  }, [refresh]);

  const value = useMemo(
    () => ({ range, refresh, tick, setRange, setRefresh, refreshNow, lastUpdated, markUpdated }),
    [range, refresh, tick, setRange, setRefresh, refreshNow, lastUpdated, markUpdated],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useTime(): TimeCtx {
  const v = useContext(Ctx);
  if (!v) throw new Error("TimeProvider missing");
  return v;
}

export interface ApiState<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
}

export function useApi<T>(path: string | null, query: Query = {}): ApiState<T> {
  const { tick, markUpdated } = useTime();
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const [local, setLocal] = useState(0);
  const key = JSON.stringify(query);

  const identity = path + JSON.stringify({ ...query, points: undefined });
  const lastIdentity = useRef<string | null>(null);

  useEffect(() => {
    if (!path) return;
    const ctl = new AbortController();
    if (lastIdentity.current !== identity) {
      setData(null);
      lastIdentity.current = identity;
    }
    setLoading(true);
    apiGet<T>(path, JSON.parse(key) as Query, ctl.signal)
      .then((d) => {
        setData(d);
        setError(null);
        markUpdated();
      })
      .catch((e: unknown) => {
        if ((e as Error).name === "AbortError") return;
        setError(e instanceof ApiError ? e : new ApiError(0, "network_error"));
      })
      .finally(() => {
        if (!ctl.signal.aborted) setLoading(false);
      });
    return () => ctl.abort();
  }, [path, key, identity, tick, local, markUpdated]);

  const reload = useCallback(() => setLocal((x) => x + 1), []);
  return { data, error, loading, reload };
}

export function refreshAllowed(range: string, refresh: RefreshKey): boolean {
  const s = REFRESH_S[refresh];
  return !LONG_RANGES.includes(range) || s === 0 || s >= LONG_REFRESH_MIN_S;
}
