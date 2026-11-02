import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";

const locales = fileURLToPath(new URL("../locales", import.meta.url));

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@locales": locales } },
  build: {
    outDir: "../app/static",
    emptyOutDir: true,
    assetsInlineLimit: 0,
    sourcemap: false,
  },
  server: {
    fs: { allow: [".", locales] },
    proxy: {
      "/api": "http://127.0.0.1:8780",
      "/login": { target: "http://127.0.0.1:8780", bypass: (req) => (req.method === "GET" ? "/index.html" : undefined) },
      "/logout": "http://127.0.0.1:8780",
    },
  },
});
