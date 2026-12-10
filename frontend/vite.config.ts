import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const backend = process.env.VITE_PROXY_TARGET ?? "http://localhost:8000";

const proxy = {
  "/api": { target: backend, changeOrigin: true },
  "/readyz": { target: backend, changeOrigin: true },
  "/healthz": { target: backend, changeOrigin: true },
  "/metrics": { target: backend, changeOrigin: true },
};

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    proxy,
  },
  preview: {
    host: true,
    port: 5173,
    proxy,
  },
});