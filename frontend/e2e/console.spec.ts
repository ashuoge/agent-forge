import { expect, test, type Page } from "@playwright/test";

/**
 * End-to-end smoke tests against the seeded local stack.
 *
 * Preconditions:
 *   - Postgres migrated and `scripts/seed_dev.py` has run
 *   - backend on http://127.0.0.1:8000
 *   - `npm run preview -- --port 5173` (or `npm run dev`) with the API proxy
 *
 * Run: `npm run e2e` (or E2E_BASE_URL=... npm run e2e).
 */

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill("owner@agentforge.local");
  await page.getByLabel("Password", { exact: true }).fill("agentforge123");
  await page.getByLabel(/^Tenant/).fill("default");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/chat/);
}

test("login reaches the chat console and survives a reload", async ({ page }) => {
  await login(page);
  await expect(page.getByRole("heading", { name: "Chat" })).toBeVisible();
  await expect(page.getByPlaceholder(/Ask a question/)).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL(/\/chat/);
  await expect(page.getByRole("heading", { name: "Chat" })).toBeVisible();
});

test("agents page lists the seeded behaviour artifact", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: /Agents/ }).click();
  await expect(page).toHaveURL(/\/agents/);
  await expect(page.getByRole("heading", { name: "Agents", exact: true })).toBeVisible();
  await expect(page.getByText("customer-support", { exact: false }).first()).toBeVisible();
});

test("tools page shows the built-in tool registry", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: /Tools/ }).click();
  await expect(page).toHaveURL(/\/tools/);
  await expect(page.getByRole("heading", { name: "Tools" })).toBeVisible();
  await expect(page.getByText("calculator", { exact: false }).first()).toBeVisible();
});

test("traces page loads and shows the empty or populated state", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: /Traces/ }).click();
  await expect(page).toHaveURL(/\/traces/);
  await expect(page.getByText(/span|trace/i).first()).toBeVisible();
});