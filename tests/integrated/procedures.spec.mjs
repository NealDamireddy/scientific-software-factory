import { randomUUID } from "node:crypto";
import { expect, test } from "playwright/test";

test("a saved worker procedure opens inside its project and survives a reload", async ({ page, request, baseURL }) => {
  async function save(path, data) {
    const response = await request.post(path, {data, headers: {Origin: baseURL}});
    expect(response.ok()).toBeTruthy();
    return response.json();
  }

  const first = await save("/api/procedures", {demo: true});
  const draft = await save(`/api/procedures/${first.id}/source`, {});
  const detail = await (await request.get(`/api/orders/${draft.id}`)).json();
  expect(detail.order.status).toBe("in_review");
  expect(detail.draft.automatic).toBe(false);
  const project = detail.order.experiment_id;
  const investigation = await save("/api/investigations", {
    project_id: project,
    request_id: randomUUID(),
    objective: detail.order.objective,
    choices: {kind: "procedure"},
  });
  expect(investigation.resources).toEqual([expect.objectContaining({id: draft.id, reused: true})]);
  const url = "/#project/" + encodeURIComponent("lab:" + project) + "/" + investigation.id;
  await page.goto(url);
  const region = page.locator(".project-investigations");
  const text = "Read the absorbance of the reference solution.";
  await expect(region.getByRole("button", {name: "Procedure", exact: true})).toHaveAttribute("aria-expanded", "true");
  await expect(region.getByRole("listitem").filter({hasText: text})).toBeVisible();
  await page.setViewportSize({width: 390, height: 844});
  await page.reload();
  await expect(region.getByRole("button", {name: "Procedure", exact: true})).toHaveAttribute("aria-expanded", "true");
  await expect(region.getByRole("listitem").filter({hasText: text})).toBeVisible();
  await expect(region.getByRole("link", {name: /review/i}).first()).toHaveAttribute("href", "#order/" + draft.id);
  const viewport = await page.evaluate(() => {
    const el = document.scrollingElement;
    return {scroll: el.scrollWidth, client: el.clientWidth};
  });
  expect(viewport.scroll).toBeLessThanOrEqual(viewport.client + 1);
});

test("the worker source form submits the chosen catalog attribution or a custom source", async ({page, baseURL}) => {
  const save = async (path, data) => {
    const response = await page.request.post(path, {headers: {Origin: baseURL}, data});
    await expect(response).toBeOK();
    return response.json();
  };
  const project = await save("/api/research-projects", {title: "Catalog attribution " + randomUUID()});
  const investigation = await save("/api/investigations", {
    project_id: project.id, request_id: randomUUID(),
    objective: "Ask a worker to draft a procedure to check wavelength accuracy on the Agilent Cary 60",
    choices: {kind: "procedure"},
  });
  const id = investigation.resources[0].id;
  // The portal test server has no procedure worker. Supply only its pending question.
  await page.route("**/api/orders/" + id + "?submission=latest", async route => {
    const response = await route.fetch();
    const data = await response.json();
    data.order.status = "in_progress";
    data.submissions = [{number: 1, worker: "Worker", passed: false, results: [],
      artifact: {needs_input: "Which calibration passage should be used?"}}];
    await route.fulfill({response, json: data});
  });
  await page.goto("/#order/" + id);
  const source = page.getByLabel("This text comes from");
  const catalogId = "agilent-cary-60-user-guide";
  await source.selectOption(catalogId);
  await page.getByLabel("Source title").fill("Calibration");
  await page.getByLabel("Method passage").fill("Record the calibration result.");

  for (const selected of [catalogId, ""]) {
    await source.selectOption(selected);
    const path = "/api/procedures/" + id + "/source";
    const sent = page.waitForResponse(res => res.url().endsWith(path) && res.request().method() === "POST");
    await page.getByRole("button", {name: "Save source and start a new draft"}).click();
    const payload = (await sent).request().postDataJSON();
    expect(payload).toEqual({title: "Calibration", text: "Record the calibration result.",
      ...(selected ? {source_id: selected} : {})});
  }
});
