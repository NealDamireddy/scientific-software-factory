import { expect, test } from "playwright/test";

test("the embedded reviewer offers only work orders and references", async ({ page }) => {
  await page.goto("/#orders");
  const nav = page.getByRole("navigation", { name: "Workspace", exact: true });
  await expect(nav.getByRole("link", { name: "Work orders", exact: true })).toBeVisible();
  expect(await nav.getByRole("link").allTextContents()).toEqual(["Work orders", "References"]);
  await expect(page.locator('a[href^="/evolve"]')).toHaveCount(0);
});

test("an assay order returns to work orders and offers no agent setup", async ({ page, request, baseURL }) => {
  const created = await request.post("/api/b12/orders", { data: { mode: "agent" }, headers: { Origin: baseURL } });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  await page.goto("/#order/" + id);
  await expect(page.getByText("This order is open for an agent to claim.")).toBeVisible();
  await expect(page.getByRole("link", { name: "← Work orders" })).toHaveAttribute("href", "#orders");
  await expect(page.getByRole("link", { name: "Connect a coding agent" })).toHaveCount(0);
});
