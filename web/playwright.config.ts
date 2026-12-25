import { defineConfig } from "@playwright/test";

// One end-to-end smoke test against the real `resink-catalog serve`, with no network after install (D10).
// It drives the Chrome already on the machine (channel "chrome"), so no browser is downloaded. Set
// E2E_CHANNEL=chromium to use a Playwright-managed browser instead (`npx playwright install chromium`).
const PORT = 8791;
const DIR = "/tmp/resink-e2e";
export const WELCOME_PORT = 8792;
export const WELCOME_DIR = "/tmp/resink-e2e-welcome";
export const SAMPLE_PORT = 8793;
export const SAMPLE_DIR = "/tmp/resink-e2e-sample";
export const PLAIN_PORT = 8794;
export const PLAIN_DIR = "/tmp/resink-e2e-plain";

export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  reporter: "list",
  use: { baseURL: `http://127.0.0.1:${PORT}`, channel: process.env.E2E_CHANNEL ?? "chrome", trace: "retain-on-failure" },
  webServer: [
    {
      // fresh data directory with a known token and the 50-file sample set
      command:
        `rm -rf ${DIR} && mkdir -p ${DIR}/home && echo e2e-token > ${DIR}/home/token && ` +
        `uv run python tests/samples.py ${DIR}/exports && ` +
        `uv run resink-catalog serve --port ${PORT} --no-browser --home ${DIR}/home`,
      cwd: "..",
      url: `http://127.0.0.1:${PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      // an empty catalog, so its first page is Welcome (e2e/welcome-workbook.spec.ts)
      command:
        `rm -rf ${WELCOME_DIR} && mkdir -p ${WELCOME_DIR}/home && echo e2e-token > ${WELCOME_DIR}/home/token && ` +
        `uv run resink-catalog serve --port ${WELCOME_PORT} --no-browser --home ${WELCOME_DIR}/home`,
      cwd: "..",
      url: `http://127.0.0.1:${WELCOME_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      // another empty catalog, for the sample that comes with the app (e2e/sample.spec.ts)
      command:
        `rm -rf ${SAMPLE_DIR} && mkdir -p ${SAMPLE_DIR}/home && echo e2e-token > ${SAMPLE_DIR}/home/token && ` +
        `uv run resink-catalog serve --port ${SAMPLE_PORT} --no-browser --home ${SAMPLE_DIR}/home`,
      cwd: "..",
      url: `http://127.0.0.1:${SAMPLE_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      // an app that was given no cloud invitation, for e2e/no-cloud.spec.ts (it restores a backup: its own catalog)
      command:
        `rm -rf ${PLAIN_DIR} && mkdir -p ${PLAIN_DIR}/home && echo e2e-token > ${PLAIN_DIR}/home/token && ` +
        `RESINK_CATALOG_CREDENTIALS_DIR=${PLAIN_DIR}/cred ` +
        `uv run resink-catalog serve --port ${PLAIN_PORT} --no-browser --home ${PLAIN_DIR}/home`,
      cwd: "..",
      url: `http://127.0.0.1:${PLAIN_PORT}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
