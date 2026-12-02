import assert from "node:assert/strict";
import test from "node:test";
import { draftStatus, nextPollDelay } from "./draft-status.ts";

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
  const running = { state: "running", attempts: 1, error: null };
  const drafting = { text: "A worker is drafting this procedure.", polling: true, canRetry: false };
  assert.deepEqual(draftStatus("drafting", running, true), drafting);
  assert.deepEqual(draftStatus("drafting", running, undefined), drafting);
});

test("a running draft whose worker has gone quiet says so and keeps polling", () => {
  assert.deepEqual(draftStatus("drafting", { state: "running", attempts: 1, error: null }, false), {
    text: "A worker started this draft, but no worker has checked in during the last 5 minutes. The draft returns to the queue if the worker does not come back.",
    polling: true, canRetry: false,
  });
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

test("a queued draft does not claim a missing worker before the answer is known", () => {
  const queued = { state: "queued", attempts: 0, error: null };
  const waiting = { text: "Queued for a drafting worker.", polling: true, canRetry: false };
  assert.deepEqual(draftStatus("drafting", queued, undefined), waiting);
  assert.deepEqual(draftStatus("drafting", null, undefined), waiting);
  assert.equal(draftStatus("drafting", queued, false).text.startsWith("Queued. No drafting worker"), true);
});

test("polling starts at 3 seconds, grows by half each time and stops growing at 30 seconds", () => {
  const delays = [nextPollDelay()];
  for (let i = 0; i < 7; i++) delays.push(nextPollDelay(delays[delays.length - 1]));
  assert.deepEqual(delays, [3000, 4500, 6750, 10125, 15188, 22782, 30000, 30000]);
});

test("a queued draft whose attempt failed says another is coming", () => {
  const retry = (error) => ({ state: "queued", attempts: 1, error, retry_in: 60 });
  const want = (text) => ({ text, polling: true, canRetry: false });
  assert.deepEqual(draftStatus("drafting", retry("The paper review was unavailable."), true),
    want("Attempt 1 of 3 failed: The paper review was unavailable. It will be tried again in a few minutes."));
  assert.deepEqual(draftStatus("drafting", retry("It broke"), undefined),
    want("Attempt 1 of 3 failed: It broke. It will be tried again in a few minutes."));
  assert.deepEqual(draftStatus("drafting", retry("Odd.."), true),
    want("Attempt 1 of 3 failed: Odd.. It will be tried again in a few minutes."));
  assert.deepEqual(draftStatus("drafting", retry(null), true),
    want("Attempt 1 of 3 failed: no details were recorded. It will be tried again in a few minutes."));
});

test("a queued draft with failed attempts still reports a missing worker first", () => {
  assert.equal(draftStatus("drafting", { state: "queued", attempts: 2, error: "x", retry_in: 5 }, false).text
    .startsWith("Queued. No drafting worker"), true);
});

test("finding_sources with no worker waits", () => {
  assert.deepEqual(draftStatus("finding_sources", null, false),
    { text: "Waiting for a worker to look for sources.", polling: true, canRetry: false });
});

test("finding_sources with a worker looks for methods", () => {
  const looking = { text: "Looking for published methods…", polling: true, canRetry: false };
  assert.deepEqual(draftStatus("finding_sources", null, true), looking);
  assert.deepEqual(draftStatus("finding_sources", { state: "running", attempts: 1, error: null }, undefined), looking);
});

test("failed source finding says so and offers a retry", () => {
  assert.deepEqual(draftStatus("finding_sources", { state: "failed", attempts: 3, error: "boom" }, true),
    { text: "Finding sources failed after 3 attempts: boom", polling: false, canRetry: true });
  assert.deepEqual(draftStatus("finding_sources", { state: "failed", attempts: 3, error: null }, false),
    { text: "Finding sources failed after 3 attempts: no details were recorded", polling: false, canRetry: true });
});

test("finding_sources keeps the attempt wording", () => {
  assert.equal(draftStatus("finding_sources", { state: "queued", attempts: 1, error: "x", retry_in: 5 }, true).text
    .startsWith("Attempt 1 of 3 failed: x"), true);
});

test("unsourced review asks for sign-off", () => {
  assert.deepEqual(draftStatus("in_review", null, true, 4),
    { text: "Unsourced draft. A reviewer must confirm each step.", polling: false, canRetry: false });
  assert.deepEqual(draftStatus("in_review", null, true, 2), none);
  assert.deepEqual(draftStatus("in_review", null, true), none);
});
