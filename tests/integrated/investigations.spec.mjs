import { expect, test } from "playwright/test";
import { randomUUID } from "node:crypto";

async function compose(page, objective, {followUp = false} = {}) {
  await page.getByRole("main").getByRole("button", {name: followUp ? "Add work" : "New experiment", exact: true}).click();
  await expect(page.getByRole("heading", {name: followUp ? "What would you like to do next?" : "What are you investigating?"})).toBeVisible();
  await page.getByLabel("Research objective").fill(objective);
  await page.getByRole("button", {name: followUp ? "Add to experiment" : "Start experiment", exact: true}).click();
}

for (const endpoint of ["research-experiments", "investigations"]) {
  test(`retries a pre-briefing ${endpoint} request after a lost response`, async ({page, baseURL}) => {
    const post = (path, data) => page.request.post("/api/" + path, {headers: {Origin: baseURL}, data});
    const project = await post("research-projects", {title: "Retry " + endpoint});
    await expect(project).toBeOK();
    const {id: projectId} = await project.json();
    const id = randomUUID();
    const objective = "Archive alignment";
    const saveQuestion = endpoint === "research-experiments";
    const choices = saveQuestion ? {} : {kind: "app"};
    const original = saveQuestion ? {project_id: projectId, request_id: id, question: objective} :
      {project_id: projectId, request_id: id, objective, choices, start_experiment: true};
    await expect(await post(endpoint, original)).toBeOK();

    await page.goto("/#home/" + encodeURIComponent("lab:" + projectId));
    await page.getByLabel("Research objective").fill(objective);
    await page.evaluate(({endpoint, projectId, objective, id, choices}) => {
      const fingerprint = JSON.stringify(["/api/" + endpoint, projectId, null, objective, null]);
      sessionStorage.setItem("research.pending-investigation", JSON.stringify({fingerprint, id, choices}));
    }, {endpoint, projectId, objective, id, choices});
    await page.reload();
    await expect(page.getByLabel("Research objective")).toHaveValue(objective);
    const retry = page.waitForRequest(req => req.url().endsWith("/api/" + endpoint) && req.method() === "POST");
    await page.getByRole("button", {name: "Start experiment", exact: true}).click();
    if (saveQuestion) await page.getByRole("button", {name: "Save experiment question"}).click();
    expect((await retry).postDataJSON()).toEqual(original);
    await expect(page).toHaveURL(new RegExp("/" + id + "$"));
    const inventory = await page.request.get("/api/research-projects?project=" + encodeURIComponent(projectId));
    expect((await inventory.json()).experiments.map(e => e.id)).toEqual([id]);
    expect(await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith("research.pending")))).toEqual([]);
  });
}

test("a project preserves its hypothesis, experiments, findings and follow-up work", async ({page}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const projectName = "Archive comparison";
  const initialHypothesis = "Archived mass readings agree across days.";
  const hypothesis = "Archived mass readings agree within each reference group.";
  const question = "Do the archive groups agree?";
  const title = "Archive group agreement";
  const finding = "Two archive groups agreed in the reference comparison.";
  const app = "Plot reference alignment";

  await page.goto("/");
  await page.getByRole("button", {name: "Create project", exact: true}).click();
  await page.getByLabel("Project name").fill(projectName);
  await page.getByLabel("Project hypothesis").fill(initialHypothesis);
  await page.getByRole("dialog").getByRole("button", {name: "Create project"}).click();
  await expect(page.getByRole("heading", {name: projectName})).toBeVisible();
  const projectURL = page.url();
  const projectId = decodeURIComponent(new URL(projectURL).hash.split("/")[1]).slice("lab:".length);
  async function inventory() {
    const res = await page.request.get("/api/research-projects?project=" + encodeURIComponent(projectId));
    expect(res.ok()).toBeTruthy();
    return res.json();
  }
  await expect(page.getByText(initialHypothesis, {exact: true})).toBeVisible();
  await page.getByRole("button", {name: "Edit hypothesis"}).click();
  await page.getByLabel("Project hypothesis").fill(hypothesis);
  await page.getByRole("button", {name: "Save hypothesis"}).click();
  await expect(page.getByText(hypothesis, {exact: true})).toBeVisible();
  await page.reload();
  await expect(page.getByText(hypothesis, {exact: true})).toBeVisible();

  const subject = "Agreement across the archive reference groups";
  await compose(page, subject);
  await page.getByRole("button", {name: "Save experiment question"}).click();
  await page.getByRole("button", {name: "Edit experiment"}).click();
  const experimentURL = page.url();
  const empty = await inventory();
  expect(empty.experiments).toHaveLength(1);
  expect(empty.experiments[0]).toMatchObject({question: subject, requests: [], resources: []});
  await expect(page.getByLabel("Research question")).toHaveValue(subject);
  await page.getByLabel("Research question").fill(question);
  await page.getByLabel("Experiment title").fill(title);
  await page.getByRole("button", {name: "Save experiment"}).click();
  await expect(page.getByRole("heading", {name: title, exact: true})).toBeVisible();
  await page.getByRole("button", {name: "Edit finding"}).click();
  await page.getByLabel("Finding", {exact: true}).fill(finding);
  await page.getByRole("button", {name: "Save finding"}).click();
  await expect(page.getByText(finding, {exact: true})).toBeVisible();

  await compose(page, "Reference alignment", {followUp: true});
  await page.getByRole("button", {name: "Plan a measurement"}).click();
  // No worker runs in this suite, so source finding waits and the researcher supplies the method.
  await expect(page.getByText("Waiting for a worker to look for sources.", {exact: true}).first()).toBeVisible();
  await page.getByLabel("Source title").fill("Reference alignment method");
  await page.getByLabel("Method passage").fill("1. Weigh each archived reference mass on the balance.\n2. Compare the readings within each reference group.");
  await page.getByRole("button", {name: "Use this method"}).click();
  // The card now shows the draft that cites the supplied method, which waits for a drafting worker.
  await expect(page.getByRole("button", {name: /^Previous draft · /})).toBeVisible();
  await expect(page.getByText("Supply the method yourself")).toHaveCount(0);
  await expect(page).toHaveURL(experimentURL);
  await compose(page, app, {followUp: true});
  await expect(page.getByText("Queued for an analysis worker.")).toBeVisible();
  await expect(page).toHaveURL(experimentURL);
  await page.reload();
  await expect(page.getByRole("heading", {name: title, exact: true})).toBeVisible();
  await expect(page.getByText(question, {exact: true})).toBeVisible();
  await expect(page.getByText(finding, {exact: true})).toBeVisible();

  const firstInventory = await inventory();
  const first = firstInventory.experiments;
  expect(first).toHaveLength(1);
  expect(first[0]).toMatchObject({title, question, finding});
  expect(first[0].requests.map(r => r.objective).sort()).toEqual(["Reference alignment", app].sort());
  const originalApp = first[0].resources.find(r => r.kind === "app");
  expect(originalApp).toBeDefined();

  await page.getByRole("navigation", {name: "Breadcrumb"}).getByRole("button", {name: projectName}).click();
  await expect(page).toHaveURL(projectURL);
  await expect(page.getByRole("button", {name: title, exact: true})).toHaveCount(1);
  await page.getByRole("button", {name: title, exact: true}).click();
  await expect(page.getByRole("heading", {name: title, exact: true})).toBeVisible();
  await expect(page).toHaveURL(experimentURL);
  await page.goto(projectURL);
  await expect(page.getByRole("heading", {name: projectName, exact: true})).toBeVisible();
  await expect(page).toHaveURL(projectURL);
  await compose(page, app);
  const history = page.locator("details").filter({has: page.getByText("Request history (1)", {exact: true})});
  await history.locator("summary").click();
  await expect(history.getByText(/Analysis app · Reused/)).toBeVisible();
  expect(page.url()).not.toBe(experimentURL);
  const siblingURL = page.url();
  // Supplying the method superseded the source-finding order with a draft that cites it.
  const sourcing = first[0].resources.find(r => r.kind === "procedure");
  expect(sourcing).toMatchObject({status: "superseded", next_order: expect.any(String)});
  const procedure = firstInventory.resources.find(r => r.id === sourcing.next_order);
  expect(procedure).toMatchObject({kind: "procedure", title: "Reference alignment"});
  await page.getByText("Use existing project work", {exact: true}).click();
  await page.getByRole("combobox", {name: "Project resource", exact: true}).selectOption(procedure.id);
  await page.getByRole("button", {name: "Attach to experiment"}).click();
  await expect(page.getByRole("button", {name: procedure.title, exact: true})).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL(siblingURL);
  await expect(page.getByRole("button", {name: procedure.title, exact: true})).toBeVisible();
  await page.getByRole("navigation", {name: "Breadcrumb"}).getByRole("button", {name: projectName}).click();
  await expect(page.getByRole("heading", {name: projectName, exact: true})).toBeVisible();
  await expect(page.getByRole("button", {name: title, exact: true})).toBeVisible();
  const projects = await inventory();
  expect(projects.hypothesis).toBe(hypothesis);
  expect(projects.experiments).toHaveLength(2);
  const sibling = projects.experiments.find(e => e.id !== first[0].id);
  expect(sibling.resources).toContainEqual(expect.objectContaining({id: procedure.id}));
  expect(sibling.requests[0].resources).toContainEqual(expect.objectContaining({id: originalApp.id, reused: true}));
  expect(projects.resources.filter(r => r.kind === "app")).toHaveLength(1);
  await expect(page.getByRole("button", {name: sibling.title, exact: true})).toBeVisible();
  expect(errors).toEqual([]);
});

test("a new experiment can use data uploaded through the project's analysis intake", async ({page, baseURL}) => {
  const lab = {id: "temperature-lab", name: "Temperature lab", instruments: [], documents: []};
  await expect(await page.request.post("/api/context/lab", {headers: {Origin: baseURL}, data: lab})).toBeOK();
  await page.goto("/");
  await page.getByRole("button", {name: "Create project", exact: true}).click();
  await page.getByLabel("Project name").fill("Temperature reference archive");
  await page.getByRole("combobox", {name: "Lab", exact: true}).selectOption({label: lab.name});
  await page.getByRole("dialog").getByRole("button", {name:"Create project"}).click();
  await expect(page.getByRole("link", {name: "Upload project readings"})).toBeVisible();
  const question = "Do thermometers agree across the archived readings?";
  await compose(page, question);
  await expect(page.getByText(question, {exact: true}).first()).toBeVisible();
  await expect(page.getByText("No data, procedures or apps attached yet.")).toBeVisible();
  await expect(page).toHaveURL(/#project\/[^/]+\/[^/]+$/);
  const sourceExperiment = page.url();
  await page.getByRole("link", {name: "Upload readings", exact: true}).click();
  await expect(page.getByLabel("What should the analysis report?")).toBeVisible();
  await page.getByLabel("Example dataset").selectOption("temperature");
  await page.getByRole("button", {name: "Load example files"}).click();
  await expect(page.getByLabel("What should the analysis report?")).toHaveValue(/temperatures/);
  await page.getByLabel("Analysis language").selectOption("matlab");
  await page.getByRole("button", {name: "Request analysis", exact: true}).click();
  await expect(page.getByText("matlab", {exact: true})).toBeVisible();
  await expect(page.getByRole("link", {name: "Download original CSV"})).toBeVisible();
  await expect(page.getByRole("link", {name: "Open research project"})).toBeVisible();
  await page.getByRole("link", {name: "Open experiment", exact: true}).click();
  await expect(page).toHaveURL(sourceExperiment);
  await expect(page.getByRole("link", {name: "readings.csv", exact: true})).toBeVisible();
  await page.getByRole("navigation", {name: "Breadcrumb"}).getByRole("button").click();
  await compose(page, "Plot readings.csv");
  const download = page.getByRole("link", {name: "readings.csv", exact: true}).first();
  await expect(download).toBeVisible();
  const source = await page.request.get(await download.getAttribute("href"));
  expect(await source.text()).toContain("voltage_mV");
});

test("a researcher can answer a worker's source question and review the successor", async ({page}) => {
  await page.goto("/#procedures");
  await page.getByRole("button", {name:"Try the procedure review example"}).click();
  await expect(page.getByText("Method source needed", {exact:true})).toBeVisible();
  await page.getByRole("button", {name:"Add example method and redraft"}).click();
  await expect(page.getByText("Read the cited passages in context")).toBeVisible();
  await expect(page.getByText("Previous draft:", {exact:false})).toBeVisible();
  await page.getByRole("button", {name:"Approve submission 1"}).click();
  await page.getByRole("button", {name:"Approve and release"}).click();
  await expect(page.getByText("Released", {exact:true}).first()).toBeVisible();
});
