import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The app is served by `rigsby listen` (client/rigsby_client/portal/server.py) from the build below.
// `npm run dev` proxies the API to a running `rigsby listen`.
const API = "http://localhost:8766";

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../rigsby_client/portal/static",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: API,
        changeOrigin: true,
        // The API only accepts writes from its own origin.
        headers: { origin: API },
      },
    },
  },
});
