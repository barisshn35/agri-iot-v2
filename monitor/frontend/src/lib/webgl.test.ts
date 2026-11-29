import { describe, expect, it } from "vitest";
import { defaultView, resolveView, webglSupported } from "./webgl";

describe("webglSupported", () => {
  it("is false where no WebGL context can be created, as in jsdom", () => {
    expect(webglSupported()).toBe(false);
  });

  it("is true when a canvas hands out a context", () => {
    const fake = { createElement: () => ({ getContext: (kind: string) => (kind === "webgl2" ? {} : null) }) };
    expect(webglSupported(fake as unknown as Document)).toBe(true);
  });

  it("is false when creating the context throws", () => {
    const fake = { createElement: () => ({ getContext: () => { throw new Error("blocked"); } }) };
    expect(webglSupported(fake as unknown as Document)).toBe(false);
  });
});

describe("resolveView", () => {
  it("falls back from 3D to the 2D map without WebGL", () => {
    expect(resolveView("3d", false)).toBe("map");
    expect(resolveView("3d", true)).toBe("3d");
    expect(resolveView("layers", false)).toBe("layers");
    expect(resolveView("bogus", true)).toBe("map");
  });
});

describe("defaultView", () => {
  it("opens the layers on a narrow screen and the map elsewhere", () => {
    expect(defaultView(390)).toBe("layers");
    expect(defaultView(1440)).toBe("map");
  });
});
