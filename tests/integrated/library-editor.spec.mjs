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
