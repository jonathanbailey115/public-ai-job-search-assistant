import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` proxies /api to a dashboard running locally (jobassist dashboard).
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:8800" } },
  build: { outDir: "dist", emptyOutDir: true, sourcemap: false },
});
