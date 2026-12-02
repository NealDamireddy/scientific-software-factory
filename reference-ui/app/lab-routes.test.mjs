import { test } from "node:test";
import assert from "node:assert/strict";
import { labViews, labNavigation, hiddenLabRoutes, visibleLabRoute } from "./lab-routes.ts";

test("fully hidden lab screens land on work orders", () => {
  for (const route of ["agents", "memory", "memory?lab=demo", "b12", "honey", "honey/HONEY-1"])
    assert.equal(visibleLabRoute(route), "orders");
});
test("every other route is left alone", () => {
  for (const route of ["home", "orders", "order/WO-1", "references?q=dye", "analysis", "analysis/new",
                       "context", "project/lab:p1", "procedures", "memoryless"])
    assert.equal(visibleLabRoute(route), route);
});
test("navigation offers only work orders and the reference library", () => {
  assert.deepEqual(Object.entries(labNavigation), [["orders", "Work orders"], ["references", "Reference library"]]);
});
test("buttons-only screens render; hidden ones do not", () => {
  for (const route of ["orders", "order", "references", "analysis", "context"]) assert.ok(Object.hasOwn(labViews, route));
  for (const route of hiddenLabRoutes) assert.ok(!Object.hasOwn(labViews, route));
});
