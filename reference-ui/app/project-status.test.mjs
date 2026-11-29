import test from "node:test";
import assert from "node:assert/strict";
import { experimentStatus } from "./project-status.ts";

const dataset = { id: "DS-1", title: "Readings", kind: "data", reused: true };

test("experiment status follows a revised procedure through its draft chain", () => {
  const experiment = {
    requests: [{ id: "R-1", resources: [{ id: "WO-1", title: "Procedure", kind: "procedure", reused: false }, { ...dataset }] }],
    resources: [dataset, { id: "WO-2", title: "Procedure", kind: "procedure", status: "needs_input", previous_orders: ["WO-1"] }],
  };
  assert.equal(experimentStatus(experiment), "Your procedure needs your input.");
});

test("experiment status matches an unrevised resource by its own id", () => {
  const experiment = {
    requests: [{ id: "R-1", resources: [{ id: "WO-1", title: "Procedure", kind: "procedure", reused: false }] }],
    resources: [dataset, { id: "WO-1", title: "Procedure", kind: "procedure", status: "open" }],
  };
  assert.equal(experimentStatus(experiment), "Your procedure is waiting for a worker.");
});
