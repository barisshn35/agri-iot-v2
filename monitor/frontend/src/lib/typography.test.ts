import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(process.cwd(), "src");
const LOCALES = join(process.cwd(), "..", "locales");

function files(dir: string, ext: RegExp): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path, ext) : ext.test(name) && !name.includes(".test.") ? [path] : [];
  });
}

const sources = files(SRC, /\.tsx?$/).map((path) => ({ path, text: readFileSync(path, "utf8") }));
const css = readFileSync(join(SRC, "styles.css"), "utf8");

describe("type system", () => {
  it("uses only the weights 400, 600 and 800", () => {
    for (const { path, text } of sources) {
      expect(text.match(/\bfont-(thin|extralight|light|medium|bold|black)\b/g), path).toBeNull();
      for (const m of text.matchAll(/fontWeight[=:][^\n]+/g)) {
        for (const w of m[0].match(/\b\d{3}\b/g) ?? []) expect(["400", "600", "800"], path).toContain(w);
      }
    }
  });

  it("uses the size tokens instead of arbitrary sizes", () => {
    for (const { path, text } of sources) expect(text.match(/\btext-\[\d[\d.]*(px|rem|em)\]/g), path).toBeNull();
  });

  it("ships only the font files of the system", () => {
    const imports = [...css.matchAll(/@import "@fontsource\/([\w-]+)\/(\d+)\.css"/g)].map((m) => `${m[1]} ${m[2]}`);
    expect(imports).toEqual(["overpass 400", "overpass 600", "overpass 800", "overpass-mono 400", "overpass-mono 600"]);
  });

  it("draws the separator with CSS instead of a dot glyph", () => {
    const dots = /[·∙•]/;
    for (const { path, text } of sources) expect(dots.test(text), path).toBe(false);
    for (const name of ["tr.json", "en.json"]) expect(dots.test(readFileSync(join(LOCALES, name), "utf8")), name).toBe(false);
    expect(css).toMatch(/\.sep \{[^}]*border-radius: 9999px;[^}]*background: currentColor;/);
  });
});
