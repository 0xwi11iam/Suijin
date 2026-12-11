import { resolve } from "node:path";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

const rootDir = fileURLToPath(new URL(".", import.meta.url));
const { version } = JSON.parse(readFileSync(resolve(rootDir, "package.json"), "utf8")) as { version: string };

export default defineConfig({
  define: { __SUIJIN_VERSION__: JSON.stringify(version) },
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": resolve(rootDir, "src"),
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    hmr: { host: "127.0.0.1" },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rolldownOptions: {
      input: { operations: resolve(rootDir, "index.html") },
      // STABLE FILENAMES (field 2026-12-07): hashed names meant every rebuild
      // orphaned the operator's open tab — its index.html pointed at assets that
      // no longer existed, so pages came back unstyled, blank or dead. Fixed
      // names get overwritten in place: an open tab survives every rebuild.
      output: {
        entryFileNames: "assets/operations.js",
        chunkFileNames: "assets/[name].js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
});
