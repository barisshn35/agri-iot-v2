import { describe, expect, it } from "vitest";
import { hashParams, hashRoute } from "./hashparams";

describe("hash routes and parameters", () => {
  it("splits the route from its parameters", () => {
    expect(hashRoute("#/overview?view=layers&screenshot=1")).toBe("overview");
    expect(hashRoute("#/field")).toBe("field");
    expect(hashRoute("")).toBe("");
  });

  it("reads the parameters after the route", () => {
    const params = hashParams("#/overview?view=layers&screenshot=1");
    expect(params.get("view")).toBe("layers");
    expect(params.get("screenshot")).toBe("1");
    expect(hashParams("#/overview").get("view")).toBeNull();
  });
});
