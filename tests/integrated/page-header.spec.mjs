import { expect, test } from "playwright/test";

const topLevel = [
  ["#instruments", "Instruments"],
  ["#knowledge", "Lab knowledge"],
  ["#experiments", "All experiments"],
  ["#connectors", "Connectors"],
  ["#skills", "Skills"],
];

test("top-level pages name themselves once", async ({page}) => {
  for (const [route, name] of topLevel) {
    await page.goto("/" + route);
    const main = page.getByRole("main");
    await expect(main.getByRole("heading", {level: 1, name, exact: true})).toBeVisible();
    await expect(main.getByText(name, {exact: true})).toHaveCount(1);
  }
});

test("top bar holds only the data-source badge", async ({page}) => {
  await page.goto("/#instruments");
  const bar = page.locator("header.ws-topbar");
  await expect(bar).toHaveText("Lab Factory");
  await expect(bar.getByRole("button", {name: "Lab Factory"})).toHaveCount(0);

  await page.goto("/#connectors");
  await expect(bar).toHaveText("Simulation mode");
  await bar.getByRole("button", {name: "Simulation mode"}).click();
  await expect(page.getByRole("dialog", {name: "Simulation mode"})).toBeVisible();
});

test("long experiment titles wrap on a phone", async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await page.goto("/#experiment/vitamin-b12-concentration");
  await expect(page.getByRole("heading", {level: 1, name: "Vitamin B12 concentration"})).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

const breadcrumb = page => page.getByRole("navigation", {name: "Breadcrumb"});

test("instrument and article pages crumb back to their list", async ({page}) => {
  await page.goto("/#instruments");
  await page.getByRole("button", {name: /UV–Vis spectrometer/}).click();
  await expect(breadcrumb(page).getByRole("button")).toHaveText(["Instruments"]);
  await breadcrumb(page).getByRole("button", {name: "Instruments"}).click();
  await expect(page).toHaveURL(/#instruments$/);

  await page.goto("/#knowledge");
  await page.getByRole("button", {name: /Reading an absorbance time course/}).click();
  await expect(breadcrumb(page).getByRole("button")).toHaveText(["Lab knowledge"]);
  await breadcrumb(page).getByRole("button", {name: "Lab knowledge"}).click();
  await expect(page).toHaveURL(/#knowledge$/);
});

test("workflow detail pages crumb back to their list", async ({page}) => {
  for (const [kind, label] of [["analysis-apps", "Analysis apps"], ["procedures", "Procedures"]]) {
    await page.goto(`/#${kind}/MISSING-1`);
    await expect(breadcrumb(page).getByRole("button")).toHaveText([label]);
    await expect(page.getByRole("button", {name: /^Back to/})).toHaveCount(0);
    await breadcrumb(page).getByRole("button", {name: label}).click();
    await expect(page).toHaveURL(new RegExp(`#${kind}$`));
  }
});

test("seeded experiment uses the shared header", async ({page}) => {
  await page.goto("/#experiment/vitamin-b12-concentration");
  const header = page.locator("header.ws-pageheader");
  await expect(header.getByRole("heading", {level: 1, name: "Vitamin B12 concentration"})).toBeVisible();
  await expect(breadcrumb(page).getByRole("button")).toHaveText(["B12 quantification"]);
  await expect(page.getByRole("button", {name: /^Back to/})).toHaveCount(0);
  await expect(header.getByText("Verified", {exact: true})).toBeVisible();
  await expect(header.getByText("UV–Vis spectrometer")).toBeVisible();
  await breadcrumb(page).getByRole("button", {name: "B12 quantification"}).click();
  await expect(page.getByRole("heading", {level: 1, name: "B12 quantification"})).toBeVisible();
});

test("short crumbs are not truncated", async ({page}) => {
  for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: 900});
    await page.goto("/#experiment/vitamin-b12-concentration");
    const crumb = breadcrumb(page).getByRole("button", {name: "B12 quantification"});
    await expect(crumb).toBeVisible();
    expect(await crumb.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
  }
});

async function createProject(page, baseURL, title) {
  const response = await page.request.post("/api/research-projects", {headers: {Origin: baseURL}, data: {title}});
  await expect(response).toBeOK();
  return (await response.json()).id;
}

test("scoped composer keeps its project crumb before the prompt", async ({page, baseURL}) => {
  const title = "Header crumb " + Date.now();
  const id = await createProject(page, baseURL, title);
  await page.goto("/#home/" + encodeURIComponent("lab:" + id));
  await expect(breadcrumb(page).getByRole("button")).toHaveText([title]);
  await expect(breadcrumb(page).locator('[aria-current="page"]')).toHaveText("New experiment");
  const crumbFirst = await page.evaluate(() => {
    const crumb = document.querySelector('nav[aria-label="Breadcrumb"] button');
    const prompt = document.querySelector('textarea[aria-label="Research objective"]');
    return !!(crumb && prompt && crumb.compareDocumentPosition(prompt) & Node.DOCUMENT_POSITION_FOLLOWING);
  });
  expect(crumbFirst).toBe(true);
});

test("an unavailable project experiment still crumbs back to its project", async ({page, baseURL}) => {
  const title = "Stale crumb " + Date.now();
  const id = await createProject(page, baseURL, title);
  await page.goto("/#project/" + encodeURIComponent("lab:" + id) + "/STALE-1");
  await expect(page.getByText("That experiment is unavailable in this project.")).toBeVisible();
  await expect(page.getByRole("heading", {level: 1, name: "Experiment unavailable"})).toBeVisible();
  await expect(breadcrumb(page).getByRole("button")).toHaveText([title]);
  await breadcrumb(page).getByRole("button", {name: title}).click();
  await expect(page.getByRole("heading", {level: 1, name: title, exact: true})).toBeVisible();
});

test("article descriptions use the shared header style", async ({page}) => {
  await page.goto("/#knowledge");
  await page.getByRole("button", {name: /Reading an absorbance time course/}).click();
  const description = page.locator(".ws-pageheader-description");
  await expect(description).toBeVisible();
  expect(await description.evaluate(el => getComputedStyle(el).fontSize)).toBe("14px");
});

test("long project names do not widen the page", async ({page, baseURL}) => {
  await page.setViewportSize({width: 390, height: 844});
  const title = "Spectroscopic characterisation of cobalamin degradation ".repeat(2).trim() + " " + Date.now();
  const id = await createProject(page, baseURL, title);
  await page.goto("/#home/" + encodeURIComponent("lab:" + id));
  await expect(breadcrumb(page).getByRole("button")).toHaveText([title]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
