/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The build goes straight into the Python package, which serves it (`serve` mounts src/resink_catalog/static).
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../src/resink_catalog/static", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:8765", "/iceberg": "http://127.0.0.1:8765" } },
  // styles.css is read in theme.test.ts (its contrast); other CSS stays out of the tests
  test: {
    css: { include: [/styles\.css/] },
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    globals: true,
    exclude: ["e2e/**", "e2e-spider/**", "node_modules/**"],
    // Measured under full processor load: the slowest test (31 clicks on a tree of 413 data sets) takes up to 5.3 s,
    // nearly all of it in jsdom and the test tools (the page's own work is about 30 ms a click). Set once for all
    // tests, with room for slow shared CI machines; the fast-CI rule allows up to 60 s.
    testTimeout: 20_000,
  },
});
