import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";

const locales = fileURLToPath(new URL("../locales", import.meta.url));
const PRELOAD = /^overpass-(latin|latin-ext)-(400|600)-normal-[\w-]+\.woff2$/;

function preloadFonts(): Plugin {
  return {
    name: "agri-preload-fonts",
    apply: "build",
    transformIndexHtml: {
      order: "post",
      handler(_html, ctx) {
        const files = Object.keys(ctx.bundle ?? {}).filter((name) => PRELOAD.test(name.split("/").pop() ?? "")).sort();
        return files.map((name) => ({
          tag: "link",
          attrs: { rel: "preload", href: `/${name}`, as: "font", type: "font/woff2", crossorigin: "" },
          injectTo: "head" as const,
        }));
      },
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), preloadFonts()],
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
