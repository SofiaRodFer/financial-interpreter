import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  base: "/static/documents/",
  plugins: [react()],
  build: {
    rollupOptions: {
      input: { index: 'index.html', navigation: 'src/app/finance-navigation.tsx' },
      output: { entryFileNames: (chunk) => chunk.name === 'navigation' ? 'navigation.js' : 'assets/[name]-[hash].js' },
    },
    outDir: "../src/financial_interpreter/static/documents",
    emptyOutDir: true,
    assetsDir: "assets",
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8765",
      "/static": "http://127.0.0.1:8765",
    },
  },
});
