import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  workers: 1,
  use: {
    baseURL: process.env.NANCY_SMOKE_URL ?? "http://localhost:3000",
    channel: process.env.NANCY_BROWSER_CHANNEL || undefined,
    screenshot: "only-on-failure"
  }
});
