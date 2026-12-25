import path from "node:path";
import { fileURLToPath } from "node:url";
import tailwind from "@tailwindcss/postcss";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

// Builds the frontend of the desktop companion (apps/desktop) with the web app's toolchain and dependency
// tree, so both use the same React, the same components and the same typed API client. The companion has
// no node_modules of its own for the frontend.
//   npm run desktop:dev      dev server on 4110 (what `tauri dev` loads)
//   npm run desktop:build    static files in apps/desktop/dist (what `tauri build` bundles)
//   npm run desktop:preview  serves that build on 4110 with /api forwarded (the "browser build")
const web = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(web, "../desktop");
const apiOrigin = (process.env.CP_API_ORIGIN ?? "http://127.0.0.1:4201").replace(/\/$/, "");
const port = Number(process.env.CP_DESKTOP_PORT ?? 4110);

/** Package imports written in apps/desktop/src are looked up from apps/web, where the packages are installed. */
function sharedDependencies(): Plugin {
  const anchor = path.join(web, "src", "desktop-anchor.ts");
  const own = path.join(desktop, "src") + path.sep;
  return {
    name: "careerpilot-shared-dependencies",
    enforce: "pre",
    async resolveId(source, importer, options) {
      if (!importer || !path.normalize(importer).startsWith(own)) return null;
      if (source.startsWith(".") || source.startsWith("/") || source.startsWith("\0") || source.startsWith("@/") || path.isAbsolute(source)) return null;
      return this.resolve(source, anchor, { ...options, skipSelf: true });
    },
  };
}

const proxy = { "/api": { target: apiOrigin, changeOrigin: true } };

export default defineConfig({
  root: desktop,
  base: "./",
  plugins: [sharedDependencies(), react()],
  resolve: {
    alias: [
      { find: /^next\/link$/, replacement: path.join(desktop, "src", "shims", "link.tsx") },
      { find: /^@\//, replacement: path.join(web, "src") + "/" },
    ],
  },
  css: { postcss: { plugins: [tailwind()] } },
  clearScreen: false,
  server: { host: "127.0.0.1", port, strictPort: true, proxy, fs: { allow: [web, desktop] } },
  preview: { host: "127.0.0.1", port, strictPort: true, proxy },
  build: { outDir: path.join(desktop, "dist"), emptyOutDir: true, target: "es2022", sourcemap: false },
});
