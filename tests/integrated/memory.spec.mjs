import { expect, test } from "playwright/test";

test("a researcher sees that reuse waits on the steward and can create new work", async ({page, baseURL}) => {
  const created = await page.request.post("/api/research-projects", {headers: {Origin: baseURL}, data: {title: "Waiting study"}});
  await expect(created).toBeOK();
  const {id: projectId} = await created.json();
  const question = {
    field: "procedure", options: [{id: "WO-7", title: "Use Optical handling once the PI allows it"},
                                  {id: "new", title: "Create a new procedure instead"}],
    question: "A lab steward must decide whether Optical handling from Vitamin study can be reused here " +
      "(Instrument uvvis-1 changed since release (firmware, limits or commands).). " +
      "Ask your PI, then submit again, or create a new one.",
    needs_decision: [{id: "WO-7", kind: "procedure", title: "Optical handling", origin_project: "workspace-a", warnings: []}],
  };
  const sent = [];
  await page.route("**/api/investigations", route => {
    sent.push(route.request().postDataJSON());
    return sent.length < 3 ? route.fulfill({json: question}) : route.fulfill({status: 409, json: {error: "Stop here."}});
  });
  await page.goto("/#home/" + encodeURIComponent("lab:" + projectId));
  await page.getByLabel("Research objective").fill("Optical handling");
  await page.getByRole("button", {name: "Start experiment", exact: true}).click();
  await expect(page.getByText(question.question)).toBeVisible();
  await page.getByRole("button", {name: "Use Optical handling once the PI allows it"}).click();
  await expect.poll(() => sent.length).toBe(2);
  await expect(page.getByText(question.question)).toBeVisible();
  await expect(page.getByLabel("Research objective")).toHaveValue("Optical handling");
  await page.getByRole("button", {name: "Create a new procedure instead"}).click();
  await expect.poll(() => sent.length).toBe(3);
  expect(sent.map(body => body.choices.procedure)).toEqual([undefined, "WO-7", "new"]);
  expect(new Set(sent.map(body => body.request_id)).size).toBe(1);
});
