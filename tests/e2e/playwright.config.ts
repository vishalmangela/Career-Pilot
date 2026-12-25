import path from "node:path";
import { defineConfig } from "@playwright/test";
import { AUTH_FILE, ROOT, WEB } from "./tools/session.mjs";

// Browser tests against the running stack (scripts/e2e_stack.py: API 4201, sandbox 4202, sandbox mode only)
// and the production build of the web app on 4100. The installed Microsoft Edge is used; nothing is downloaded.
// One worker: the suite shares one synthetic account, and the database is shared with other local projects.
const EVIDENCE = path.join(ROOT, "tests", "evidence", "e2e");

export default defineConfig({
  testDir: "./specs",
  timeout: 300_000,
  expect: { timeout: 60_000 },
  workers: 1,
  fullyParallel: false,
  retries: 0,
  forbidOnly: true,
  globalSetup: "./global-setup.ts",
  outputDir: path.join(EVIDENCE, "artifacts"),
  reporter: [["list"], ["json", { outputFile: path.join(EVIDENCE, "playwright.raw.json") }]],
  use: {
    channel: "msedge",
    baseURL: WEB,
    storageState: AUTH_FILE,
    viewport: { width: 1366, height: 900 },
    actionTimeout: 60_000,
    navigationTimeout: 120_000,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    acceptDownloads: true,
  },
});
