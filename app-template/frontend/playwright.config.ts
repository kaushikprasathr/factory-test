import { defineConfig } from "@playwright/test";

// Starts the whole app, then opens it in Chromium. The database is the one in DATABASE_URL.
const page = "http://127.0.0.1:4173";

export default defineConfig({
  testMatch: "e2e/**/*.spec.ts",
  outputDir: "/tmp/playwright",
  reporter: "list",
  workers: 1, // the tests share one database
  timeout: 20_000,
  use: { baseURL: page, actionTimeout: 5_000 },
  forbidOnly: true, // test.only would hide the other tests
  updateSnapshots: "none", // a new snapshot would save whatever the app shows now, right or wrong
  webServer: [
    {
      command:
        "if [ -f alembic.ini ]; then uv run --quiet alembic upgrade head; fi && " +
        "uv run --quiet uvicorn app.main:app --port 8000 --log-level warning",
      cwd: "../backend",
      url: "http://127.0.0.1:8000/health",
    },
    {
      command:
        "node node_modules/vite/bin/vite.js build --logLevel warn && " +
        "node node_modules/vite/bin/vite.js preview --host 127.0.0.1 --port 4173 --strictPort",
      url: page,
    },
  ],
});
