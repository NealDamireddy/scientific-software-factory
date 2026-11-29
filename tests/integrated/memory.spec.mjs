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
