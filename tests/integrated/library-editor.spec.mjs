import { expect, test } from "playwright/test";

test("a missing search badge cannot turn an existing source into an empty editor", async ({page, baseURL}) => {
  const sourceId = "agilent-cary-60-user-guide";
  const original = "The saved shared edition.";
  const saved = await page.request.post("/api/library", {
    headers: {Origin: baseURL}, data: {source_id: sourceId, text: original},
  });
  await expect(saved).toBeOK();

  // The search endpoint still returns its catalog findings when the library lookup fails.
  await page.route("**/api/references/search?*", async route => {
    const response = await route.fetch();
    const result = await response.json();
    for (const finding of result.findings) delete finding.library_text;
    await route.fulfill({response, json: result});
  });
  await page.route("**/api/library", route =>
    route.fulfill({status: 503, json: {error: "Library temporarily unavailable"}}), {times: 1});

  await page.goto("/#references?instrument=agilent-cary-60&q=Check%20wavelength%20accuracy");
  const card = page.locator("#source-" + sourceId);
  const toggle = card.locator(".source-text summary");
  await toggle.click();
  const editor = card.getByLabel("Source text", {exact: true});
  const submit = card.getByRole("button", {name: "Save to library"});
  await expect(card.getByText("Library temporarily unavailable")).toBeVisible();
  await expect(editor).toBeDisabled();
  await expect(submit).toBeDisabled();

  await toggle.click();
  await toggle.click();
  await expect(editor).toHaveValue(original);
  await expect(submit).toBeEnabled();
  await expect(toggle).toHaveText("Revise source text");
});

test("saving one source preserves the other editor and the order selections", async ({page}) => {
  await page.goto("/#references?instrument=thermo-orion-star-a211&q=Measure%20the%20pH%20of%20water");
  const cards = page.locator(".source-card");
  const first = cards.nth(0);
  const second = cards.nth(1);
  await first.locator(".source-text summary").click();
  await second.locator(".source-text summary").click();
  await first.getByLabel("Source text", {exact: true}).fill("New shared source passage.");
  const pending = second.getByLabel("Source text", {exact: true});
  await pending.fill("Still editing this second source.");
  const selection = second.getByRole("checkbox");
  await selection.check();
  const draft = page.getByLabel("Ask the worker for a source-grounded draft");
  await draft.check();

  await first.getByRole("button", {name: "Save to library"}).click();
  await expect(page.getByText("Source text saved.", {exact: true})).toBeVisible();
  await expect(first.getByText("Text in library", {exact: true})).toBeVisible();
  await expect(first.locator(".source-text summary")).toHaveText("Revise source text");
  await expect(pending).toBeVisible();
  await expect(pending).toHaveValue("Still editing this second source.");
  await expect(selection).toBeChecked();
  await expect(draft).toBeChecked();
});
