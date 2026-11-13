/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Dev: `IDO_API_PROXY=http://127.0.0.1:8000 npm run dev` proxies /api to a local API,
// so the dashboard and API share an origin (no CORS needed in development).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: process.env.IDO_API_PROXY
    ? { proxy: { "/api": { target: process.env.IDO_API_PROXY, changeOrigin: true } } }
    : undefined,
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
