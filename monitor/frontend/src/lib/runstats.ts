export interface LiveWindow {
  t: number;
  n_results: number | null;
  n_expected: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
  queue_len: number | null;
  decision_cpu: number | null;
}

type NumericKey = Exclude<keyof LiveWindow, "t">;

export function messageRate(windows: LiveWindow[]): number | null {
  if (windows.length < 2) return null;
  const last = windows[windows.length - 1];
  const previous = windows[windows.length - 2];
  const span = last.t - previous.t;
  if (span <= 0 || last.n_results === null) return null;
  return last.n_results / span;
}

export function missing(window: LiveWindow): number | null {
  if (window.n_results === null || window.n_expected === null) return null;
  return Math.max(0, window.n_expected - window.n_results);
}

export function latest(windows: LiveWindow[], key: NumericKey): number | null {
  for (let i = windows.length - 1; i >= 0; i -= 1) {
    const value = windows[i][key];
    if (value !== null && Number.isFinite(value)) return value;
  }
  return null;
}
