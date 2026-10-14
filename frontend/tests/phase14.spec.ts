import { expect, test } from "@playwright/test";

test("research and observation controls are honest, isolated and responsive", async ({ page, request }) => {
  const paperBefore = await (await request.get("/api/account")).json();
  const stateBefore = await (await request.get("/api/paper-session/status")).json();
  test.skip(stateBefore.state === "running" || stateBefore.open_positions > 0,
    "Observation smoke must never interrupt a running paper account");
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto("/");
  const research = page.getByRole("region", { name: "Historical Research", exact: true });
  const forward = page.getByRole("region", { name: "Forward Validation", exact: true });
  await expect(research.getByText(/HYPOTHETICAL RETROSPECTIVE RESEARCH/)).toBeVisible();
  await expect(research.getByText("Unavailable", { exact: true })).toBeVisible();
  await research.getByLabel("Historical date", { exact: true }).fill("2026-09-07");
  await research.getByRole("button", { name: "Start Research", exact: true }).click();
  await expect(page.locator(".evidence-access [role=alert]")).toContainText("No research exchange session");
  await forward.getByRole("button", { name: "Start Recording", exact: true }).click();
  await expect(forward.locator(".pill")).toHaveText("RECORDING");
  expect((await (await request.get("/api/paper-session/status")).json()).state).toBe(stateBefore.state);
  await forward.getByRole("button", { name: "Stop Recording", exact: true }).click();
  await expect(forward.locator(".pill")).toHaveText("STOPPED");
  await forward.getByRole("button", { name: "Replay Recording", exact: true }).click();
  await expect(forward.getByText(/COMPARED|INSUFFICIENT_REPLAY_EVIDENCE/, { exact: true })).toBeVisible();
  const downloadPromise = page.waitForEvent("download");
  await forward.getByRole("button", { name: "Export Validation Report", exact: true }).click();
  expect((await downloadPromise).suggestedFilename()).toBe("nancey-forward-coverage.json");
  for (const viewport of [{ width: 1440, height: 1100 }, { width: 390, height: 844 }, { width: 412, height: 915 }, { width: 768, height: 1024 }]) {
    await page.setViewportSize(viewport);
    await forward.scrollIntoViewIfNeeded();
    expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
    await page.screenshot({ path: `../reports/phase14-private/ui-${viewport.width}.png` });
  }
  const paperAfter = await (await request.get("/api/account")).json();
  expect(paperAfter.cash).toBe(paperBefore.cash);
  expect((await (await request.get("/api/paper-session/status")).json()).trades_today).toBe(stateBefore.trades_today);
  expect(errors).toEqual([]);
});
