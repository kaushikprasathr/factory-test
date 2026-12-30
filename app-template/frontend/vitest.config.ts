import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  test: {
    include: ["tests/**/*.test.{ts,tsx}"],
    environment: "jsdom", // a simulated browser
    setupFiles: ["./vitest.setup.ts"],
    // Three ways a test could pass without proving anything:
    allowOnly: false, // test.only would hide the other tests
    expect: { requireAssertions: true }, // a test without expect() checks nothing
    update: "none", // a new snapshot would save whatever the app shows now, right or wrong
  },
});
