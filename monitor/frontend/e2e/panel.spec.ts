import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const PAGES = ["overview", "overview?view=layers", "overview?view=3d", "overview?view=table", "resources", "live", "field", "infra", "network", "alerts", "campaign", "compare"];
const LOGIN = join(process.cwd(), "..", ".demo-e2e", "login.txt");
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const FAMILIES = ["Overpass", "Overpass Mono"];

test.beforeEach(async ({ page }) => {
  const [username, password] = readFileSync(LOGIN, "utf8").trim().split(/\r?\n/);
  expect((await page.request.post("/login", { data: { username, password } })).ok()).toBe(true);
});

for (const target of PAGES) {
  test(target, async ({ page }, info) => {
    const problems: string[] = [];
    page.on("console", (m) => { if (m.type() === "error") problems.push(`console: ${m.text()}`); });
    page.on("pageerror", (e) => problems.push(`page: ${e.message}`));
    page.on("response", (r) => { if (r.status() >= 400) problems.push(`${r.status()} ${r.url()}`); });

    await page.goto(`/#/${target}`);
    await page.waitForLoadState("networkidle");
    await expect(page.locator("main h1")).toBeVisible();
    await page.evaluate(() => document.fonts.ready);

    const axe = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    const severe = axe.violations
      .filter((v) => v.impact === "critical" || v.impact === "serious")
      .map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(", ")}`);
    expect(severe).toEqual([]);

    const fallback = await page.evaluate((families) => {
      const out: string[] = [];
      for (const el of Array.from(document.querySelectorAll("body *"))) {
        const own = Array.from(el.childNodes).some((n) => n.nodeType === 3 && (n.textContent ?? "").trim());
        if (!own) continue;
        const first = getComputedStyle(el).fontFamily.split(",")[0].trim().replace(/^["']|["']$/g, "");
        if (!families.includes(first)) out.push(`${el.tagName.toLowerCase()} ${first}`);
      }
      return [...new Set(out)];
    }, FAMILIES);
    expect(fallback).toEqual([]);

    expect(await page.evaluate(() => document.documentElement.lang)).toBe("tr");
    expect(await page.evaluate(() => /[·∙•]/.test(document.body.innerText))).toBe(false);
    expect(await page.locator(".sep").evaluateAll((items) => items.every((el) => el.getBoundingClientRect().width > 0))).toBe(true);

    if (process.env.E2E_SHOTS) {
      await page.screenshot({ path: join(process.env.E2E_SHOTS, `${info.project.name}_${target.replace(/[?=]/g, "-")}.png`), fullPage: true });
    }
    expect(problems).toEqual([]);
  });
}

for (const target of ["infra", "network", "field", "alerts", "live", "campaign"]) {
  test(`${target} over 90 days`, async ({ page }) => {
    const problems: string[] = [];
    page.on("console", (m) => { if (m.type() === "error") problems.push(`console: ${m.text()}`); });
    page.on("pageerror", (e) => problems.push(`page: ${e.message}`));
    page.on("response", (r) => { if (r.status() >= 400) problems.push(`${r.status()} ${r.url()}`); });
    await page.addInitScript(() => {
      localStorage.setItem("agri-monitor:range", "90d");
      localStorage.setItem("agri-monitor:refresh", "10s");
    });
    await page.goto(`/#/${target}`);
    await page.waitForLoadState("networkidle");
    await expect(page.locator("main h1")).toBeVisible();
    expect(await page.locator("select").first().inputValue()).toBe("90d");
    const refresh = page.locator("select").nth(1);
    expect(["off", "5m", "15m", "30m", "1h"]).toContain(await refresh.inputValue());
    if (target === "infra" || target === "network") await expect(page.getByText(/5 dk özet|5 min summary/).first()).toBeVisible();
    const axe = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    expect(axe.violations.filter((v) => v.impact === "critical" || v.impact === "serious").map((v) => v.id)).toEqual([]);
    if (process.env.E2E_SHOTS) {
      await page.screenshot({ path: join(process.env.E2E_SHOTS, `${info(target)}.png`), fullPage: true });
    }
    expect(problems).toEqual([]);
  });
}

function info(target: string): string {
  return `long-90d_${target}`;
}
