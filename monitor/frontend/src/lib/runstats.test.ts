import { describe, expect, it } from "vitest";
import { latest, messageRate, missing } from "./runstats";

const w = (t: number, n: number | null, extra: Record<string, number | null> = {}) => ({
  t, n_results: n, n_expected: 120, p50_ms: 80, p95_ms: 200, queue_len: 3, decision_cpu: 0.4, ...extra,
});

describe("messageRate", () => {
  it("divides the last window's results by its length", () => {
    expect(messageRate([w(0, 100), w(10, 150)])).toBe(15);
  });

  it("is null without two windows, a positive gap or a count", () => {
    expect(messageRate([])).toBeNull();
    expect(messageRate([w(0, 100)])).toBeNull();
    expect(messageRate([w(10, 100), w(10, 100)])).toBeNull();
    expect(messageRate([w(0, 100), w(10, null)])).toBeNull();
  });
});

describe("missing", () => {
  it("counts expected minus received, never below zero", () => {
    expect(missing(w(0, 100))).toBe(20);
    expect(missing(w(0, 130))).toBe(0);
    expect(missing(w(0, null))).toBeNull();
  });
});

describe("latest", () => {
  it("takes the newest non-null value of a key", () => {
    expect(latest([w(0, 1, { p95_ms: 210 }), w(10, 1, { p95_ms: null })], "p95_ms")).toBe(210);
    expect(latest([], "p95_ms")).toBeNull();
  });
});
