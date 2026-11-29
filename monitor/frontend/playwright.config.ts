import { defineConfig } from "@playwright/test";

const PORT = Number(process.env.E2E_PORT ?? 8790);
const PYTHON = process.env.PYTHON ?? "python";

const sizes = [
  { name: "light-1440", colorScheme: "light", width: 1440 },
  { name: "dark-1440", colorScheme: "dark", width: 1440 },
  { name: "light-390", colorScheme: "light", width: 390 },
  { name: "dark-390", colorScheme: "dark", width: 390 },
] as const;

export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  workers: 4,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    channel: process.env.PW_CHANNEL ?? "chrome",
    locale: "tr-TR",
    timezoneId: "Europe/Istanbul",
    bypassCSP: true,
    launchOptions: { args: ["--enable-unsafe-swiftshader"] },
  },
  projects: sizes.map((s) => ({ name: s.name, use: { colorScheme: s.colorScheme, viewport: { width: s.width, height: 900 } } })),
  webServer: {
    command: `${PYTHON} -m dev.demo --scenario fog-run-faults --campaign --root .demo-e2e --port ${PORT} --prom-port ${PORT + 400}`,
    cwd: "..",
    url: `http://127.0.0.1:${PORT}/healthz`,
    timeout: 120_000,
    reuseExistingServer: false,
  },
});
