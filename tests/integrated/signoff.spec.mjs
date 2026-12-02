import { expect, test } from "playwright/test";

test("the sign-off dialog shows each unsourced step's amounts", async ({page, request, baseURL}) => {
  const save = async (path, data) => {
    const response = await request.post(path, {data, headers: {Origin: baseURL}});
    expect(response.ok()).toBeTruthy();
    return response.json();
  };
  const first = await save("/api/procedures", {demo: true});
  const draft = await save(`/api/procedures/${first.id}/source`, {});
  // The portal test server has no worker to write an unsourced draft. Mark the demo draft's steps unsourced,
  // with the guessed amounts a reviewer has to check, as an unsourced draft carries them.
  await page.route("**/api/orders/" + draft.id + "?submission=latest", async route => {
    const response = await route.fetch();
    const data = await response.json();
    const steps = data.submissions.at(-1).artifact.steps;
    steps.forEach(step => { step.unsourced = true; });
    steps[0].amounts = [{what: "reference solution", value: 2.5, unit: "mL"},
                        {what: "buffer", value: 0.25, unit: "mL"}];
    delete steps[1].amounts;
    await route.fulfill({response, json: data});
  });
  await page.goto("/#order/" + draft.id);
  await page.getByRole("button", {name: /^Approve submission/}).click();
  const rows = page.locator("#signoff-steps .signoff-step");
  await expect(rows.first()).toContainText("reference solution 2.5 mL, buffer 0.25 mL");
  await expect(rows.nth(1).locator(".signoff-amounts")).toHaveCount(0);
});
