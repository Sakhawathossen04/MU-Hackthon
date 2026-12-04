import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const api = process.env.CHABAGAN_API || "http://127.0.0.1:8080";
const paths = ["/incidents", "/services", "/slo", "/budget", "/fixtures", "/autonomy", "/calibration", "/notifications", "/prs",
  "/metrics", "/alerts", "/healthz", "/readyz", "/dashboard", "/history", "/revisions", "/observations", "/observability", "/admin"];

export default defineConfig({
  plugins: [react()],
  base: "/",
  server: { port: 5173, proxy: Object.fromEntries(paths.map((p) => [p, api])) },
  build: { outDir: "dist", sourcemap: false },
});
