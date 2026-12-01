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
