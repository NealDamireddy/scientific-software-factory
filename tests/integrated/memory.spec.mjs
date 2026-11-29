import { readFileSync } from "node:fs";
import { expect, test } from "playwright/test";

test("memory panel verifies an observed note", async ({ page, request, baseURL }) => {
  async function send(path, data) {
    const response = await request.post(path, {data, headers: {Origin: baseURL}});
    expect(response.ok(), path).toBeTruthy();
    return response.json();
  }
  const session = await (await request.get("/api/session")).json();
  const data = JSON.parse(readFileSync("lab-factory/examples/uvvis-lab.json", "utf8"));
  data.id = "memory-lab";
  data.name = "Memory Lab";
  await send("/api/context/lab", data);
  await send("/api/memory/labs/memory-lab/stewards", {person: session.reviewer});
  await send("/api/memory/labs/memory-lab/notes", {text: "Warm the lamp for ten minutes."});

  await page.goto("/#memory");
  await page.getByLabel("Lab", {exact: true}).selectOption("memory-lab");
  const observed = page.getByRole("region", {name: "Observed items"});
  const item = observed.getByRole("listitem").filter({hasText: "Warm the lamp for ten minutes."});
  await expect(item).toContainText("Not verified by a lab steward");
  await item.getByRole("button", {name: "Verify"}).click();
  const verified = page.getByRole("region", {name: "Verified items"});
  await expect(verified.getByRole("listitem").filter({hasText: "Warm the lamp for ten minutes."})).toBeVisible();
  await expect(observed.getByRole("listitem").filter({hasText: "Warm the lamp"})).toHaveCount(0);

  await page.getByLabel("Steward name").fill("Dr. Second");
  await page.getByRole("button", {name: "Add steward"}).click();
  await expect(page.getByRole("region", {name: "Stewards"})).toContainText("Dr. Second");
});

test("memory panel names reuse requests and what changed", async ({page, request, baseURL}) => {
  const data = JSON.parse(readFileSync("lab-factory/examples/uvvis-lab.json", "utf8"));
  data.id = "reuse-lab";
  data.name = "Reuse Lab";
  const response = await request.post("/api/context/lab", {data, headers: {Origin: baseURL}});
  expect(response.ok()).toBeTruthy();
  const detail = "Instrument uvvis-1 changed since release (firmware, limits or commands).";
  await page.route("**/api/memory/labs/reuse-lab/queue", route => route.fulfill({json: {observed: [], verified: [], reuse: [{
    resource_id: "WO-7", resource_title: "Optical handling", origin_project: "workspace-a",
    origin_project_title: "Vitamin study", target_project: "workspace-b", target_project_title: "Riboflavin study",
    requested_by: "Student", warnings: [{code: "instrument_changed", instrument_id: "uvvis-1", detail}]}]}}));
  await page.goto("/#memory?lab=reuse-lab");
  const item = page.getByRole("region", {name: "Reuse requests"}).getByRole("listitem").first();
  await expect(item).toContainText("Optical handling from Vitamin study for Riboflavin study, requested by Student");
  await expect(item).toContainText("WO-7 · project workspace-b");
  await expect(item.getByRole("listitem")).toHaveText(detail);
});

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
