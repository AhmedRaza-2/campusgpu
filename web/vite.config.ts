import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development the portal runs on :5173 and forwards API + session traffic to the server on :8000.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/s": { target: "http://127.0.0.1:8000", ws: true },
    },
  },
  build: { outDir: "dist", sourcemap: false },
});
