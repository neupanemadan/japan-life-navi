/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// Dev server on port 3000 (the redirect URI of the Keycloak client `jln-web`). `/api` is
// proxied to the backend, so the browser talks to one origin and no CORS is needed locally.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const api = env.API_PROXY_TARGET || "http://localhost:8000";
  return {
    plugins: [react(), tailwindcss()],
    server: { port: 3000, strictPort: true, proxy: { "/api": { target: api } } },
    preview: { port: 3000, strictPort: true, proxy: { "/api": { target: api } } },
    test: {
      environment: "jsdom",
      setupFiles: ["src/test/setup.ts"],
      css: false,
    },
  };
});
