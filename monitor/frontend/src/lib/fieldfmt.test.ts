import { describe, expect, it } from "vitest";
import { DASH, ageTone, faultList, lastMessage, rssiTone, show } from "./fieldfmt";

describe("show", () => {
  it("renders a missing or non-finite value as a dash, never zero", () => {
    expect(show(null, (v) => `${v}`)).toBe(DASH);
    expect(show(undefined, (v) => `${v}`)).toBe(DASH);
    expect(show(Number.NaN, (v) => `${v}`)).toBe(DASH);
    expect(show(Number.POSITIVE_INFINITY, (v) => `${v}`)).toBe(DASH);
    expect(show(0, (v) => `${v} %`)).toBe("0 %");
  });

  it("keeps extreme but valid values", () => {
    expect(show(200000, (v) => `${v} lx`)).toBe("200000 lx");
    expect(show(-127, (v) => `${v} dBm`)).toBe("-127 dBm");
  });
});

describe("faultList", () => {
  it("splits, trims and drops empty names", () => {
    expect(faultList("lux;rain")).toEqual(["lux", "rain"]);
    expect(faultList(";; lux ;")).toEqual(["lux"]);
    expect(faultList(null)).toEqual([]);
    expect(faultList("")).toEqual([]);
  });

  it("caps very long names and long lists", () => {
    const long = "x".repeat(200);
    expect(faultList(long)[0].length).toBeLessThanOrEqual(40);
    expect(faultList(Array.from({ length: 30 }, (_, i) => `f${i}`).join(";"))).toHaveLength(12);
  });
});

describe("lastMessage", () => {
  it("prefers nodewatch during a run and falls back to ingest", () => {
    expect(lastMessage(1000, { up: true, last_seen: 990 }, 950)).toEqual({ age: 10, source: "nodewatch" });
    expect(lastMessage(1000, null, 950)).toEqual({ age: 50, source: "ingest" });
    expect(lastMessage(1000, { up: null, last_seen: null }, null)).toEqual({ age: null, source: null });
  });

  it("never reports a negative age for a clock ahead of the panel", () => {
    expect(lastMessage(1000, null, 1005)).toEqual({ age: 0, source: "ingest" });
  });
});

describe("tones", () => {
  it("grades the message age against the stale threshold", () => {
    expect(ageTone(5, 60)).toBe("good");
    expect(ageTone(90, 60)).toBe("warning");
    expect(ageTone(400, 60)).toBe("critical");
    expect(ageTone(null, 60)).toBe("neutral");
  });

  it("grades Wi-Fi signal strength", () => {
    expect(rssiTone(-55)).toBe("good");
    expect(rssiTone(-75)).toBe("warning");
    expect(rssiTone(-90)).toBe("critical");
    expect(rssiTone(null)).toBe("neutral");
  });
});
