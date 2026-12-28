import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Recast's Python server. The browser only ever talks to Vite in development.
const server = `http://127.0.0.1:${process.env.RECAST_PORT ?? 8600}`;

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 5180, hmr: { overlay: false }, proxy: { "/api": { target: server, ws: true } } },
  build: { target: "es2023", chunkSizeWarningLimit: 1200 },
});
