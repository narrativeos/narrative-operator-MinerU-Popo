import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const host = process.env.TAURI_DEV_HOST;

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  // 端口规划 8410-8419（本机其它项目占用 1420/1421，Tauri dev 会串到别的
  // 项目的 dev server 上）：8410 = dev server（tauri.conf.json 的 devUrl），
  // 8411 = HMR，8412-8419 留给 API 服务及其扫描回退区间。
  server: {
    port: 8410,
    strictPort: true,
    host: host || false,
    hmr: host ? { protocol: "ws", host, port: 8411 } : undefined,
  },
  build: {
    target: process.env.TAURI_PLATFORM === "windows" ? "chrome105" : "safari13",
    minify: !process.env.TAURI_ENV_DEBUG ? "esbuild" : false,
    sourcemap: !!process.env.TAURI_ENV_DEBUG,
    outDir: "dist",
  },
});
