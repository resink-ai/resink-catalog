import { defineConfig } from "@playwright/test";

// End-to-end run on a catalog made from the Spider2 SQLite import (412 tables in 30 namespaces), with a local fake
// cloud for the push steps. No network. The first run imports the databases (about 3 minutes); see e2e/spider-serve.sh.
const PORT = Number(process.env.E2E_PORT ?? 8792);

export default defineConfig({
  testDir: "e2e-spider",
  timeout: 120_000,
  workers: 1,
  reporter: "list",
  use: { baseURL: `http://127.0.0.1:${PORT}`, channel: process.env.E2E_CHANNEL ?? "chrome", trace: "retain-on-failure" },
  webServer: {
    command: "bash e2e/spider-serve.sh",
    cwd: ".",
    url: `http://127.0.0.1:${PORT}/healthz`,
    reuseExistingServer: false,
    timeout: 900_000,
    env: { E2E_PORT: String(PORT) },
  },
});
