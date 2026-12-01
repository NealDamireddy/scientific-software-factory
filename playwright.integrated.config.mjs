import { defineConfig } from "playwright/test";

// Parallel runs in one machine can set PLAYWRIGHT_PORT so their servers do not collide,
// and PLAYWRIGHT_CHROMIUM_EXECUTABLE to use an installed Chromium.
const port = Number(process.env.PLAYWRIGHT_PORT ?? 4196);
const baseURL = `http://127.0.0.1:${port}`;
const executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE;

export default defineConfig({
  testDir: "./tests/integrated",
  timeout: 100000,
  use: { baseURL, serviceWorkers: "block", launchOptions: executablePath ? { executablePath } : {} },
  webServer: {
    command: `lab-factory/.venv/bin/python lab-factory/scripts/serve_portal.py --temporary --port ${port}`,
    url: baseURL + "/api/session",
    gracefulShutdown: { signal: "SIGINT", timeout: 5000 },
  },
});
