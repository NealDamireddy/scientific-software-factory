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

test("a honey order returns to work orders", async ({ page, request, baseURL }) => {
  const created = await request.post("/api/honey/orders", { data: {}, headers: { Origin: baseURL } });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  await page.goto("/#order/" + id);
  await expect(page.getByText("This order is open for an agent to claim.")).toBeVisible();
  await expect(page.getByRole("link", { name: "← Work orders" })).toHaveAttribute("href", "#orders");
});

for (const hash of ["#agents", "#memory?lab=demo", "#b12", "#honey"]) {
  test(`old screen ${hash} lands on work orders`, async ({ page }) => {
    await page.goto("/" + hash);
    await expect(page).toHaveURL(/#orders$/);
    await expect(page.getByRole("heading", { name: "Work orders", exact: true })).toBeVisible();
  });
}

test("the old reviewer page opens the workspace", async ({ page }) => {
  await page.goto("/index.html");
  expect(new URL(page.url()).pathname).toBe("/");
  await expect(page.getByText("What are you investigating?")).toBeVisible();
});

test("search offers only work orders and the reference library under Lab", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /^Search/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: /Work orders/ })).toBeVisible();
  const lab = dialog.locator(".ws-searchresults button").filter({ has: page.locator("small", { hasText: /^Lab$/ }) });
  expect(await lab.locator("span").allTextContents()).toEqual(["Work orders", "Reference library"]);
});

test("orders open from the list", async ({ page, request, baseURL }) => {
  const created = await request.post("/api/b12/orders", { data: { mode: "agent" }, headers: { Origin: baseURL } });
  expect(created.status()).toBe(201);
  const { id: agentOrder } = await created.json();

  const project = await request.post("/api/research-projects", { data: { title: "Surface check" }, headers: { Origin: baseURL } });
  expect(project.ok()).toBe(true);
  const { id: projectId } = await project.json();
  await page.goto("/#analysis/new?project=" + encodeURIComponent(projectId));
  await page.getByLabel("Example dataset").selectOption("temperature");
  await page.getByRole("button", { name: "Load example files" }).click();
  await expect(page.getByLabel("What should the analysis report?")).toHaveValue(/temperatures/);
  await page.getByRole("button", { name: "Request analysis", exact: true }).click();
  await expect(page).toHaveURL(/#order\//);
  const tabularOrder = new URL(page.url()).hash.split("/")[1];
  expect(tabularOrder).not.toBe(agentOrder);

  for (const [id, expectedBack] of [[agentOrder, "← Work orders"], [tabularOrder, "← Analysis workspace"]]) {
    await page.goto("/#orders");
    await expect(page.getByRole("heading", { name: "Work orders", exact: true })).toBeVisible();
    await page.locator(`a[href="#order/${id}"]`).first().click();
    await expect(page).toHaveURL(new RegExp("#order/" + id + "$"));
    const back = page.getByRole("link", { name: expectedBack });
    await expect(back).toBeVisible();
    await back.click();
    await expect(page).toHaveURL(/#(orders|analysis)$/);
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
  }
});

test("workspace buttons still open lab context", async ({ page }) => {
  await page.goto("/#instruments");
  await page.getByRole("button", { name: "Add instrument" }).first().click();
  await expect(page.getByRole("heading", { name: "Lab context" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Lab operations" })).toHaveAttribute("aria-current", "page");
});

test("the workspace keeps its content security policy", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });
  await page.exposeFunction("recordPolicyViolation", (directive, url) => errors.push(`${directive}: ${url}`));
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (event) =>
      window.recordPolicyViolation(event.effectiveDirective, event.blockedURI));
  });
  const root = await page.goto("/");
  expect(root.headers()["content-security-policy"]).toContain("script-src 'self'");
  await expect(page.getByText("What are you investigating?")).toBeVisible();
  await page.goto("/#orders");
  await expect(page.getByRole("heading", { name: "Work orders", exact: true })).toBeVisible();
  await page.goto("/#references");
  await expect(page.getByRole("heading", { name: "Reference library", exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("the service stays reachable", async ({ request }) => {
  expect((await request.get("/api/session")).ok()).toBe(true);
  expect((await request.post("/mcp", { data: {} })).status()).toBe(401);
});
