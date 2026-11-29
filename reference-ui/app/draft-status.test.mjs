import assert from "node:assert/strict";
import test from "node:test";
import { draftStatus } from "./draft-status.ts";

const none = { text: "", polling: false, canRetry: false };

test("a draft that is not drafting has no status", () => {
  assert.deepEqual(draftStatus("in_review", null, true), none);
  assert.deepEqual(draftStatus("needs_input", { state: "running", attempts: 1, error: null }, true), none);
});

test("a failed draft shows its error and offers a retry", () => {
  assert.deepEqual(
    draftStatus("drafting", { state: "failed", attempts: 3, error: "boom" }, true),
    { text: "Drafting failed after 3 attempts: boom", polling: false, canRetry: true },
  );
  assert.deepEqual(
    draftStatus("drafting", { state: "failed", attempts: 3, error: null }, false),
    { text: "Drafting failed after 3 attempts: no details were recorded", polling: false, canRetry: true },
  );
});

test("a running draft reports a worker", () => {
  assert.deepEqual(
    draftStatus("drafting", { state: "running", attempts: 1, error: null }, false),
    { text: "A worker is drafting this procedure.", polling: true, canRetry: false },
  );
});

test("a queued draft depends on whether a worker is connected", () => {
  const queued = { state: "queued", attempts: 0, error: null };
  assert.deepEqual(draftStatus("drafting", queued, true),
    { text: "Queued for a drafting worker.", polling: true, canRetry: false });
  assert.deepEqual(draftStatus("drafting", queued, false), {
    text: "Queued. No drafting worker has checked in during the last 5 minutes, so this draft will wait until one is running.",
    polling: true, canRetry: false,
  });
});

test("a missing author behaves as queued", () => {
  assert.deepEqual(draftStatus("drafting", null, true),
    { text: "Queued for a drafting worker.", polling: true, canRetry: false });
  assert.equal(draftStatus("drafting", null, false).text.startsWith("Queued. No drafting worker"), true);
});
