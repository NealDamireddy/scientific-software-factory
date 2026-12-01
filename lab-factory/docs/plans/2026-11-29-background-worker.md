# Background Worker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move every model call out of web requests: queue procedure drafts, let one worker process claim and complete all authored work over the agent API, bound and surface failures, and make the researcher's page poll.

**Architecture:** `source_drafter` exposes its existing phases (claim, author, commit, fail) so a remote worker can run the model phase; three new MCP tools carry a draft job to and from the worker; a heartbeat table records which workers are connected; routes return immediately; a new `labfactory worker` loop handles drafts plus the existing app, plot and tabular work; the workspace polls and reports queue state.

**Tech Stack:** Python 3.11+, SQLite through `labfactory.store.Store` (hosted through `_RequestStore`), Starlette routes in `hosted.py`, FastMCP tools in `hosted_mcp.py`/`mcp_server.py`, the `mcp` client in the worker, pytest; Next.js 16 / React 19 / TypeScript in `reference-ui/`.

**Spec:** `lab-factory/docs/specs/2026-11-29-background-worker-design.md`

## Global Constraints

- No new dependencies in `lab-factory/pyproject.toml` or any `package.json`.
- Backend commands run from `lab-factory/`: `uv run --locked pytest tests -q` (575 passed at baseline; every task ends with the whole suite green).
- Workspace commands run from `reference-ui/`: `npm run typecheck` and `node --experimental-strip-types --test app/*.test.mjs app/review-skills/*.test.mjs` (57 passed at baseline).
- After Task 4, no route handler in `hosted.py` may call `source_drafter.complete`, `source_drafter.author` or anything that reaches `lab_codex_worker.run_worker`.
- Hosted transaction rule: requests run through `_RequestStore` (`src/labfactory/hosted_storage.py`), where any exception that passes through a `store.transaction()` context marks the request rollback-only even if caught later. Validate before entering a transaction; never catch an error that crossed one and then return success.
- A draft is committed only when the caller's token equals the job's current lease token, the order has no submission, and the candidate passes `source_drafter._problems`.
- Exact values: `MAX_ATTEMPTS = 3` draft attempts; draft lease unchanged (`TIMEOUT * 16 + 60` seconds); heartbeat written at most once every 60 seconds per worker (`HEARTBEAT_EVERY = 60`); a worker is connected within `FRESH = 300` seconds; analysis-request claim lease `CLAIM_LEASE = 1800` seconds; worker default poll interval 5 seconds; error text stored for a failed draft is at most 500 characters.
- The existing `python -m labfactory.tabular_worker` command and its tests keep working.
- Match the surrounding code: compact modules, module-level functions, `store.connection.execute` for SQL, `ContextError` for bad input, `WorkOrderError` for a state conflict, `NotFound` for missing rows.
- End every commit message with these two lines:
  `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`
  `Claude-Session: https://claude.ai/code/session_012WxettJr7VWz4Cu9jtMkg1`

## Review Focus

1. A draft that fails every time must stop after three attempts and say why. Tests in Task 1 (`test_three_failures_stop_further_claims`) and Task 6 (`test_worker_reports_a_failed_draft_and_moves_on`).
2. A worker whose lease expired, or a second worker, must not be able to commit over another's draft. Test in Task 1 (`test_commit_requires_the_current_lease`).
3. A worker that submits a candidate failing verification must be refused and the job stay claimable. Test in Task 3 (`test_submit_rejects_a_candidate_that_fails_verification`).
4. A queued draft with no worker connected must say so instead of looking like it is in progress. Tests in Task 4 (`test_detail_reports_queue_state`) and Task 7 (`draftStatus` cases).
5. A worker that dies mid-job must not strand an analysis request forever. Test in Task 5 (`test_expired_claim_can_be_taken_over`).

---

### Task 1: Draft jobs: claim, author, commit, fail

**Files:**
- Modify: `lab-factory/src/labfactory/source_drafter.py`
- Modify: `lab-factory/src/labfactory/store.py` (`_SCHEMA`: add `procedure_author_failures`)
- Test: `lab-factory/tests/test_draft_jobs.py`

**Interfaces:**
- Consumes: the existing `_acquire`, `_prepare`, `_problems`, `generate`, `complete`, `register`, `TIMEOUT`, `WORKER`, `DraftUnavailable`; `first_draft.detail(store, order_id)`; `labfactory.context.to_dict`, `lab_from_dict`, `experiment_from_dict`.
- Produces (all in `source_drafter.py`):
  - `MAX_ATTEMPTS = 3`
  - `next_job(store) -> str | None` — the oldest order (by `work_orders.rowid`) that has a `procedure_author_jobs` row with a free lease (`token IS NULL OR expires < unixepoch()`), no submission, and fewer than `MAX_ATTEMPTS` recorded failures.
  - `claim(store, order_id: str | None = None) -> dict | None` — leases `order_id` (or `next_job`) and returns `{"work_order_id": str, "token": str, "lab": dict, "experiment": dict, "context": dict}` (lab and experiment from `to_dict` of the pinned context, so pinned library documents are included); `None` when nothing can be leased. A named order that has reached `MAX_ATTEMPTS` is not leased.
  - `author(lab, exp, context) -> dict` — everything `complete` does today between acquiring and committing, with no store access. Returns the **outcome** `{"candidate": dict, "plan": list, "input_kind": str | None, "decision_report": <json> | None, "paper_report": <json> | None, "corrections": list}`. Raises `DraftUnavailable` exactly where `complete` does today.
  - `commit(store, work_order_id: str, token: str, outcome: dict) -> dict` — returns `first_draft.detail`. Raises `WorkOrderError("This draft is no longer held by this worker.")` when the token is not the current lease or the order already has a submission, and `WorkOrderError("The draft failed verification: " + "; ".join(problems))` when `_problems` is not empty. On success writes exactly what `complete`'s commit writes today, clears the lease and deletes the order's failure row.
  - `fail(store, work_order_id: str, token: str, error: str) -> dict` — if the token is the current lease: clears the lease and records one more failed attempt with `error[:500]`. Returns `job_state`. A stale token changes nothing.
  - `retry(store, work_order_id: str) -> dict` — deletes the failure row so the job can be claimed again; raises `NotFound` when the order has no author job. Returns `job_state`.
  - `job_state(store, work_order_id: str) -> dict | None` — `None` when the order has no author job or already has a submission; otherwise `{"state": "queued" | "running" | "failed", "attempts": int, "error": str | None}` (`failed` at `MAX_ATTEMPTS`; `running` while a lease is unexpired; else `queued`).
  - `complete(run_store, pending)` keeps its signature and observable behavior, now composed of `claim`, `author`, `commit`, and `fail` on any exception before re-raising.

- [ ] **Step 1: Write the failing tests** in `lab-factory/tests/test_draft_jobs.py`

Build a registered-author order the way `tests/test_source_drafter.py` and `tests/test_briefing_delivery.py` do (a lab and experiment with a source document so `first_draft.start` registers the source drafter; monkeypatch `decision_evidence.prepare`, `decision_evidence.review` and `source_drafter.generate` as those files do). Tests:

- `test_claim_returns_a_serializable_job`: `claim(store)` returns the five keys; `json.dumps(job)` succeeds; `lab_from_dict(job["lab"])` and `experiment_from_dict(job["experiment"], allow_unassigned=True)` equal the order's pinned context; `job_state` is `{"state": "running", "attempts": 0, "error": None}`; a second `claim(store)` returns `None`.
- `test_author_then_commit_matches_complete`: for two identical orders, one finished with `complete(...)` and one with `claim` → `author(lab, exp, context)` (objects rebuilt from the job dict) → `commit`, the resulting `first_draft.detail` dicts are equal apart from order ids, and the rows in `procedure_decision_evidence` match apart from the order id.
- `test_commit_requires_the_current_lease`: `commit` with a wrong token raises `WorkOrderError` and writes no submission; after a successful commit, a second `commit` with the same token raises `WorkOrderError`.
- `test_commit_rejects_a_candidate_that_fails_verification`: an outcome whose candidate is `{"steps": []}` (or any candidate for which `_problems` is non-empty) raises `WorkOrderError` starting `"The draft failed verification"`, writes no submission, and leaves the lease held by that token.
- `test_fail_releases_the_lease_and_counts_the_attempt`: after `fail(store, id, token, "boom " * 200)`, `job_state` is `{"state": "queued", "attempts": 1, "error": <500 characters>}` and `claim(store)` leases it again; `fail` with a stale token changes nothing.
- `test_three_failures_stop_further_claims`: after three claim-and-fail rounds `job_state["state"] == "failed"`, `next_job(store) is None`, `claim(store)` and `claim(store, order_id)` return `None`; `retry` returns state `queued` with attempts 0 and the job can be claimed again.
- `test_next_job_is_oldest_first_and_skips_leased_and_submitted`: with three author orders, `next_job` returns the first; after it is claimed, the second; an order with a submission is never returned.
- `test_complete_counts_a_failure_and_still_raises`: with `generate` raising, `complete(...)` raises `DraftUnavailable`, the lease is free, and `job_state["attempts"] == 1`.
- `test_job_state_is_none_without_a_job_or_after_submission`.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `cd lab-factory && uv run --locked pytest tests/test_draft_jobs.py -q`
Expected: `AttributeError: module 'labfactory.source_drafter' has no attribute 'claim'`.

- [ ] **Step 3: Add the table** (key `procedure_author_failures`, after `procedure_author_jobs`)

```sql
CREATE TABLE IF NOT EXISTS procedure_author_failures (
    work_order_id TEXT PRIMARY KEY REFERENCES work_orders(id), attempts INTEGER NOT NULL,
    error TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
```

- [ ] **Step 4: Refactor `source_drafter`**

Move the body of `complete` between acquiring and committing into `author` without changing its logic or its order of model calls. `claim` wraps the existing `_acquire` (generate the token with `uuid4().hex`) and serializes its result. `commit` re-derives the lab, experiment and context from the store for verification (the same derivation `_acquire` uses, without taking a lease), checks the lease and the absence of a submission, runs `_problems`, and performs today's writes. Do every check that can raise before entering a `store.transaction()` block. `complete` calls `claim(store, order_id)` through `run_store(..., write=True)`, runs `author`, then `commit`; on a stale lease at commit it returns the current detail as today; on any exception it calls `fail` and re-raises.

- [ ] **Step 5: Run the tests and the whole suite**

Run: `cd lab-factory && uv run --locked pytest tests/test_draft_jobs.py -q && uv run --locked pytest tests -q`
Expected: all pass, including every existing test of `complete`.

- [ ] **Step 6: Commit**

```bash
git add lab-factory/src/labfactory/source_drafter.py lab-factory/src/labfactory/store.py lab-factory/tests/test_draft_jobs.py
git commit -m "Split procedure drafting into claim, author, commit and fail with bounded attempts"
```

---

### Task 2: Worker presence and drafter availability

**Files:**
- Create: `lab-factory/src/labfactory/workers.py`
- Modify: `lab-factory/src/labfactory/store.py` (`_SCHEMA`: add `worker_heartbeats`)
- Modify: `lab-factory/src/labfactory/source_drafter.py` (`available`)
- Modify: `lab-factory/src/labfactory/first_draft.py` (the one call to `source_drafter.available`)
- Test: `lab-factory/tests/test_workers.py`; update tests that monkeypatch `source_drafter.available`

**Interfaces:**
- Produces:
  - `workers.HEARTBEAT_EVERY = 60`, `workers.FRESH = 300`
  - `workers.seen(store, worker: str) -> None` — records the worker's check-in time (`unixepoch()`), writing only when there is no row or the stored time is at least `HEARTBEAT_EVERY` seconds old.
  - `workers.active(store) -> list[dict]` — `[{"worker": str, "seen_at": int, "age_seconds": int}]` for workers seen within `FRESH` seconds, most recent first.
  - `workers.any_active(store) -> bool`
  - `source_drafter.available(store) -> bool` returns `workers.any_active(store)`.

- [ ] **Step 1: Write the failing tests** in `lab-factory/tests/test_workers.py`

- `test_seen_then_active`: after `seen(store, "Bench worker")`, `active(store)` has one row with that name and `0 <= age_seconds < 5`; `any_active` is true; with an empty table it is false and `active` is `[]`.
- `test_seen_writes_at_most_once_a_minute`: two calls in a row leave `seen_at` unchanged (set the first row's `seen_at` to a known past value 10 seconds ago with SQL and assert the second call does not change it; set it 61 seconds ago and assert the call updates it).
- `test_stale_workers_are_not_active`: a row with `seen_at = unixepoch() - 301` is not returned.
- `test_drafter_is_available_only_with_a_connected_worker`: `source_drafter.available(store)` is false, then true after `seen`.

- [ ] **Step 2: Run and confirm failure**

Run: `cd lab-factory && uv run --locked pytest tests/test_workers.py -q`
Expected: `cannot import name 'workers'`.

- [ ] **Step 3: Implement**

Table: `CREATE TABLE IF NOT EXISTS worker_heartbeats (worker TEXT PRIMARY KEY, seen_at INTEGER NOT NULL)`. `seen` uses `INSERT ... ON CONFLICT(worker) DO UPDATE` guarded by the age check. Change `source_drafter.available` to take the store, and pass the store at its call site in `first_draft._compile`. Update every test that monkeypatches `source_drafter.available` so the replacement accepts one argument (`lambda *_: True`); do not change what those tests assert.

- [ ] **Step 4: Run the whole suite**

Run: `cd lab-factory && uv run --locked pytest tests -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add lab-factory/src/labfactory/workers.py lab-factory/src/labfactory/store.py lab-factory/src/labfactory/source_drafter.py lab-factory/src/labfactory/first_draft.py lab-factory/tests
git commit -m "Track connected workers and treat the drafter as available when one is"
```

---

### Task 3: Agent API for draft jobs

**Files:**
- Modify: `lab-factory/src/labfactory/agent.py` (`AgentTools`)
- Modify: `lab-factory/src/labfactory/hosted_mcp.py`, `lab-factory/src/labfactory/mcp_server.py`
- Test: `lab-factory/tests/test_draft_agent_api.py`; update `tests/test_hosted_mcp.py` / `tests/test_mcp_stdio.py` only where they assert the exact list of tool names

**Interfaces:**
- Consumes (Tasks 1–2): `source_drafter.claim`, `commit`, `fail`; `workers.seen`.
- Produces — three `AgentTools` methods, each exposed as an MCP tool with the same name on both transports:
  - `claim_procedure_draft(worker: str) -> dict` — records `workers.seen(store, worker)`, then returns `{"job": <claim dict>}` or `{"job": None}`.
  - `submit_procedure_draft(worker: str, work_order_id: str, token: str, outcome: dict) -> dict` — returns `{"state": <detail state>, "work_order_id": str}`; a refused commit returns `{"error": "<message>"}` (domain errors are converted by the existing `_return_domain_errors` decorator).
  - `fail_procedure_draft(worker: str, work_order_id: str, token: str, error: str) -> dict` — returns the job state dict.
  - On the hosted transport each tool rejects a call whose `worker` is not the authenticated agent's name, exactly as `claim_work_order` does, and `outcome` larger than 512 KiB of JSON is rejected with an error result.

- [ ] **Step 1: Write the failing tests** in `lab-factory/tests/test_draft_agent_api.py`

Use the direct `AgentTools(store)` style for logic and the authenticated HTTP MCP client from `tests/test_hosted_mcp.py` for transport rules.
- `test_claim_records_presence_and_returns_a_job`: `claim_procedure_draft("Bench worker")` returns a job and `workers.active(store)[0]["worker"] == "Bench worker"`; with no jobs it returns `{"job": None}` and still records presence.
- `test_submit_commits_an_authored_draft`: claim → `source_drafter.author` on the rebuilt lab and experiment (model functions monkeypatched as in Task 1's tests) → `submit_procedure_draft` returns the final state and the order has a submission.
- `test_submit_rejects_a_candidate_that_fails_verification`: returns `{"error": ...}` containing `"failed verification"`, no submission exists, and a following `fail_procedure_draft` with the same token records an attempt and frees the job.
- `test_submit_with_a_stale_token_is_refused`.
- `test_fail_counts_the_attempt`.
- `test_hosted_tools_require_the_callers_own_name`: over the hosted MCP transport, each of the three tools called with another worker's name returns an error result and changes nothing; an oversized `outcome` is rejected.
- `test_tools_are_listed_on_both_transports`: the three names appear in `list_tools()` for the hosted and stdio servers.

- [ ] **Step 2: Run and confirm failure**

Run: `cd lab-factory && uv run --locked pytest tests/test_draft_agent_api.py -q`
Expected: `AttributeError: 'AgentTools' object has no attribute 'claim_procedure_draft'`.

- [ ] **Step 3: Implement**

Add the methods to `AgentTools` with `_return_domain_errors`. Register them in `hosted_mcp.py` beside `claim_work_order` (same worker-name check, write store for all three) and in `mcp_server.py`. Update the module docstrings that say "four operations". If an existing test asserts the exact tool list, extend that list; change nothing else in it.

- [ ] **Step 4: Run the whole suite**

Run: `cd lab-factory && uv run --locked pytest tests -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add lab-factory/src/labfactory/agent.py lab-factory/src/labfactory/hosted_mcp.py lab-factory/src/labfactory/mcp_server.py lab-factory/tests
git commit -m "Let an authenticated worker claim, submit and fail procedure drafts"
```

---

### Task 4: Routes return at once and report queue state

**Files:**
- Modify: `lab-factory/src/labfactory/hosted.py` (`investigate`, `automatic_procedure`; new `procedure_retry`, `connected_workers`; routes; CORS path list)
- Modify: `lab-factory/src/labfactory/first_draft.py` (`detail`)
- Create: `lab-factory/tests/drafting.py` (test helper, not a test module)
- Test: `lab-factory/tests/test_queued_drafting.py`; update the existing tests that expected a draft to finish inside the request

**Interfaces:**
- Consumes: `source_drafter.job_state`, `retry`, `complete`; `workers.active`.
- Produces:
  - `POST /api/investigations` returns `200` with the result at once; a new source-drafter procedure has `status == "drafting"`. No `503` is produced by drafting.
  - `POST /api/procedure-drafts` and `POST /api/procedure-drafts/{id}/answers` return the detail with `202` when `state == "drafting"`, otherwise `201`, at once.
  - `first_draft.detail(...)["author"]` is `source_drafter.job_state(store, order_id)` (`None` or `{"state", "attempts", "error"}`).
  - `POST /api/procedure-drafts/{id}/retry` (reviewer; body `{}`) → `200` with the detail; `404` for an order with no author job; `409` (`WorkOrderError("This draft has not failed.")`) unless the author state is `failed`.
  - `GET /api/workers` (reviewer) → `{"workers": workers.active(store), "connected": bool}`.
  - Test helper `tests/drafting.py`: `finish_drafts(run_store) -> list[str]` runs `source_drafter.complete` for every claimable job in turn and returns the order ids it completed; a job whose completion raises is left failed-once and its exception is re-raised only if `raise_errors=True` is passed.

- [ ] **Step 1: Write the failing tests** in `lab-factory/tests/test_queued_drafting.py` (HTTP client as in `tests/test_source_drafter.py`)

- `test_start_returns_at_once_with_a_queued_draft`: with `source_drafter.generate` replaced by a function that fails the test if called, `POST /api/procedure-drafts` for a source-drafter experiment returns `202`, `state == "drafting"`, `author == {"state": "queued", "attempts": 0, "error": None}`.
- `test_investigation_returns_at_once`: same guard; `POST /api/investigations` for a project with documents returns `200` and the procedure resource has `status == "drafting"`.
- `test_worker_completion_is_visible_on_the_next_read`: after `finish_drafts(...)`, `GET /api/procedure-drafts/{id}` shows a final state and `author is None`.
- `test_detail_reports_queue_state`: `queued` before any claim; `running` after `source_drafter.claim`; after three `fail` calls `failed` with attempts 3 and the error text.
- `test_retry_resets_a_failed_draft`: `POST …/retry` on a failed draft returns `200` with `author.state == "queued"`; on a queued draft `409`; on a deterministic (method-drafter) order `404`; without a session `401`.
- `test_answer_returns_at_once`: answering a source-drafter question returns `202` with the successor in state `drafting`.
- `test_workers_endpoint_lists_connected_workers`: `{"workers": [], "connected": false}` at first; after `workers.seen`, one worker and `connected` true; `401` without a session.
- `test_no_route_reaches_the_model`: with `lab_codex_worker.run_worker` (as imported in `source_drafter`, `decision_evidence` and `paper_review`) replaced by a function that raises `AssertionError`, start, answer, investigate and both GETs all succeed.

- [ ] **Step 2: Run and confirm failure**

Run: `cd lab-factory && uv run --locked pytest tests/test_queued_drafting.py -q`
Expected: failures (the guard is tripped; `author` key missing; routes 404).

- [ ] **Step 3: Implement the route changes**

Remove the completion calls and their `DraftUnavailable` handling from `investigate` and `automatic_procedure`. Add `author` to `first_draft.detail`. Add the two handlers and routes; add `/api/workers` to the research-origin CORS path list (the `/api/procedure-drafts` prefix is already there).

- [ ] **Step 4: Port the existing tests**

Tests that POSTed and expected the draft to be finished in the response must now: assert the immediate `202`/`drafting` response where they asserted completion, call `finish_drafts(...)` (from `tests/drafting.py`; add `tests` to the import path the way other helper imports in this suite work, or load it through `conftest.py` as a fixture named `finish_drafts`), then read the detail with `GET`. Tests about an interrupted model call or overlapping replays (`tests/test_source_drafter.py`, `tests/test_decision_evidence.py`) keep their intent in the new contract: a failed completion leaves the draft `drafting` with `author.attempts == 1` and a later completion finishes the same order; a duplicate POST with the same `request_id` returns the same queued draft and creates no second job. Keep every assertion about the drafted content, the decision evidence and the paper review unchanged.

- [ ] **Step 5: Run the whole suite**

Run: `cd lab-factory && uv run --locked pytest tests -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add lab-factory/src/labfactory/hosted.py lab-factory/src/labfactory/first_draft.py lab-factory/tests
git commit -m "Queue procedure drafts instead of drafting inside the request"
```

---

### Task 5: Leases for analysis requests

**Files:**
- Modify: `lab-factory/src/labfactory/analysis_requests.py` (`claim`, `listing`, `submit`, `answer`)
- Modify: `lab-factory/src/labfactory/store.py` (`_SCHEMA`: add `analysis_claims`)
- Test: `lab-factory/tests/test_analysis_claims.py`

**Interfaces:**
- Produces:
  - `analysis_requests.CLAIM_LEASE = 1800`
  - `claim(store, key, worker)`: as today, plus it records `expires = unixepoch() + CLAIM_LEASE` for the request; a claim by the same worker renews the lease; a claim by a **different** worker succeeds when the request is `in_progress` and its lease has expired or was never recorded (the request's `worker` becomes the new worker), and is refused as today while the lease is live.
  - `listing(...)` rows gain `"stale": True` for an `in_progress` request whose lease has expired or is missing; other rows are unchanged (no key).
  - A successful `submit` and an `answer` delete the request's lease row.

- [ ] **Step 1: Write the failing tests** in `lab-factory/tests/test_analysis_claims.py`

- `test_live_claim_blocks_another_worker` (today's behavior, now with a lease row present).
- `test_expired_claim_can_be_taken_over`: after setting the lease's `expires` to the past with SQL, worker B's `claim` succeeds, `detail(...)["worker"] == "B"`, and worker A's `submit` is then refused.
- `test_claim_without_a_lease_row_can_be_taken_over` (a request claimed before this change: delete the row with SQL).
- `test_same_worker_renews_the_lease`.
- `test_listing_marks_stale_claims_only`: a live `in_progress` row has no `stale` key; an expired one has `stale is True`; `open` rows are unchanged.
- `test_submit_and_answer_clear_the_lease`.

- [ ] **Step 2: Run and confirm failure**

Run: `cd lab-factory && uv run --locked pytest tests/test_analysis_claims.py -q`
Expected: failures (no `CLAIM_LEASE`; takeover refused).

- [ ] **Step 3: Implement**

Table: `CREATE TABLE IF NOT EXISTS analysis_claims (request_id TEXT PRIMARY KEY, expires INTEGER NOT NULL)`. Decide takeover before any write; raise the existing refusal before entering a transaction where possible.

- [ ] **Step 4: Run the whole suite, then commit**

Run: `cd lab-factory && uv run --locked pytest tests -q`
Expected: all pass.

```bash
git add lab-factory/src/labfactory/analysis_requests.py lab-factory/src/labfactory/store.py lab-factory/tests/test_analysis_claims.py
git commit -m "Expire analysis-request claims so another worker can take over"
```

---

### Task 6: The worker loop and the local launcher

**Files:**
- Create: `lab-factory/src/labfactory/worker.py`
- Modify: `lab-factory/src/labfactory/tabular_worker.py` (extract the connection and the eligible-work listing; `once` keeps its behavior)
- Modify: `lab-factory/src/labfactory/cli.py` (subcommand `worker`)
- Modify: `lab-factory/scripts/serve_portal.py` (`--worker`; `--drift-worker` becomes an alias), `lab-factory/scripts/install_analysis_worker.py` (run the new module once per interval)
- Modify: `package.json` at the repository root (`start` passes `--worker`)
- Modify: `lab-factory/docs/hosted.md`, `lab-factory/README.md`
- Test: `lab-factory/tests/test_worker.py`

**Interfaces:**
- Consumes: MCP tools `claim_procedure_draft`, `submit_procedure_draft`, `fail_procedure_draft` (Task 3) and the existing four; `source_drafter.author`, `DraftUnavailable`; `tabular_worker.process` and its listing rules; `"stale"` on listings (Task 5).
- Produces:
  - `tabular_worker.connect(url: str, token: str)` — an async context manager yielding an initialized MCP `ClientSession` (the URL validation and client setup that `once` does today).
  - `tabular_worker.candidates(session, worker: str) -> list[str]` — the ids `once` would consider, in its order, now also including `in_progress` analysis requests marked `stale`.
  - `worker.draft_step(session, worker: str) -> bool` — claims one draft, runs `source_drafter.author` in a thread, submits it; on any exception from authoring calls `fail_procedure_draft` with `str(exc)`; returns whether a job was claimed.
  - `worker.analysis_step(session, worker: str, failures: dict[str, int]) -> bool` — processes the first candidate whose failure count is below 3; an exception increments that id's count and is logged; returns whether a job was processed successfully.
  - `async worker.run(url, token, worker, *, interval=5.0, once=False, stop=lambda: False) -> None` — each cycle opens a session, runs `draft_step` then `analysis_step`, and sleeps `interval` only when neither did work; any exception in a cycle (including connection errors) is logged to stderr and the loop continues; `once=True` runs one cycle.
  - `worker.main(argv=None) -> int` with `--url`, `--worker`, `--token-file` (or env `LAB_FACTORY_AGENT_TOKEN`), `--interval` (default 5), `--once`. `python -m labfactory.worker` and `labfactory worker …` both run it.
  - `serve_portal.py --worker`: runs `worker.run` against the local server under the identity `Local worker` with a generated token (as `--drift-worker` does today), only when `shutil.which("codex")` finds a CLI; otherwise prints `No Codex CLI found: queued work waits for a worker.` and serves without one.

- [ ] **Step 1: Write the failing tests** in `lab-factory/tests/test_worker.py`

Use a fake session object exposing `call_tool` in the shape `tabular_worker._call` expects (read `tests/test_tabular_worker.py` for the existing fake), driven by an in-memory `AgentTools(store)` where practical.
- `test_draft_step_authors_and_submits`: with one queued draft and the model functions monkeypatched, `draft_step` returns True and the order has a submission.
- `test_draft_step_returns_false_without_work`.
- `test_worker_reports_a_failed_draft_and_moves_on`: `source_drafter.author` raising `DraftUnavailable("no model")` → `draft_step` returns True, the job's attempts is 1 with that error, and nothing is raised.
- `test_three_failed_drafts_are_not_claimed_again`: after three cycles the fourth `draft_step` returns False.
- `test_analysis_step_skips_a_job_after_three_failures`: `tabular_worker.process` raising for one id increments its count each call; once it reaches 3 the step moves to the next candidate.
- `test_candidates_include_stale_claims` and `test_once_behaves_as_before` (the existing `tabular_worker` tests still pass unchanged).
- `test_run_once_survives_a_connection_error`: `run(..., once=True)` with `connect` raising `OSError` returns without raising and logs to stderr.
- `test_main_requires_a_token`: no file and no env → exit code 2 (argparse error).
- `test_cli_has_a_worker_subcommand`: `labfactory worker --help` exits 0.

- [ ] **Step 2: Run and confirm failure**

Run: `cd lab-factory && uv run --locked pytest tests/test_worker.py -q`
Expected: `cannot import name 'worker'`.

- [ ] **Step 3: Implement the worker and the extraction in `tabular_worker`**

`draft_step` rebuilds the lab and experiment with `lab_from_dict` / `experiment_from_dict(..., allow_unassigned=True)` and runs `source_drafter.author` with `asyncio.to_thread`. Log one line per event to stderr prefixed `Worker:`.

- [ ] **Step 4: Launcher, installer, package script**

`serve_portal.py`: add `--worker`; keep `--drift-worker` accepted with the same effect; replace the stage-plot-only database loop with `worker.run(..., stop=lambda: server.should_exit)`. `install_analysis_worker.py`: the launchd program becomes `python -I -m labfactory.worker --once --url … --worker … --token-file …`. Root `package.json`: append ` --worker` to the `start` script.

- [ ] **Step 5: Document**

`lab-factory/docs/hosted.md`: replace the "Background analysis worker" section with one that says: the server queues drafts, apps, plots and tabular analyses and never runs a model; run `labfactory worker --url <site>/mcp --worker <agent name> --token-file <path>` on any machine with a signed-in Codex CLI; the agent must be configured in `LABFACTORY_AGENTS`; several workers may run; a draft that fails three times stops and shows its error with **Try drafting again**; an analysis claim expires after 30 minutes; a suggested poll interval of 15 to 30 seconds against a hosted site (`--interval`); on the Vercel Blob backend each heartbeat is a whole-database write, at most once a minute per worker. `lab-factory/README.md`: in the local quickstart, say `npm start` runs a local worker when a Codex CLI is installed and how to run one against another server.

- [ ] **Step 6: Run the whole suite, then commit**

Run: `cd lab-factory && uv run --locked pytest tests -q`
Expected: all pass.

```bash
git add lab-factory/src/labfactory/worker.py lab-factory/src/labfactory/tabular_worker.py lab-factory/src/labfactory/cli.py lab-factory/scripts/serve_portal.py lab-factory/scripts/install_analysis_worker.py package.json lab-factory/docs/hosted.md lab-factory/README.md lab-factory/tests/test_worker.py
git commit -m "Add one worker that drafts procedures and authors analysis work over the agent API"
```

---

### Task 7: Workspace polls and reports queue state

**Files:**
- Modify: `reference-ui/app/research-api.ts` (`researchRequest`; `Procedure` type)
- Create: `reference-ui/app/draft-status.ts`, `reference-ui/app/draft-status.test.mjs`
- Modify: `reference-ui/app/research-workflows.tsx` (`DraftDetail`)
- Modify: `reference-ui/app/project-investigations.tsx` (project inventory read; status labels)
- Modify: `reference-ui/app/workspace.tsx` (composer handling of a queued draft, only if it relied on the thrown error)
- Modify: `reference-ui/app/research-workflows.css`, `reference-ui/README.md`

**Interfaces:**
- Consumes: draft detail `state`, `author: {state: "queued" | "running" | "failed"; attempts: number; error: string | null} | null`; `GET workers` → `{workers, connected}`; `POST procedure-drafts/{id}/retry`.
- Produces (`draft-status.ts`, pure):
  - `export type AuthorState = { state: "queued" | "running" | "failed"; attempts: number; error: string | null } | null`
  - `draftStatus(state: string, author: AuthorState, connected: boolean): { text: string; polling: boolean; canRetry: boolean }` with exactly:
    - state not `drafting` → `{text: "", polling: false, canRetry: false}`
    - `failed` → `{text: "Drafting failed after 3 attempts: " + (error || "no details were recorded"), polling: false, canRetry: true}`
    - `running` → `{text: "A worker is drafting this procedure.", polling: true, canRetry: false}`
    - `queued` (or `author` null) and `connected` → `{text: "Queued for a drafting worker.", polling: true, canRetry: false}`
    - `queued` (or `author` null) and not `connected` → `{text: "Queued. No drafting worker has checked in during the last 5 minutes, so this draft will wait until one is running.", polling: true, canRetry: false}`

- [ ] **Step 1: Write the failing test** `reference-ui/app/draft-status.test.mjs`

One assertion per case above with `assert.deepEqual`, plus: a `failed` author with `error: null` uses `no details were recorded`; `author: null` behaves as `queued`.

- [ ] **Step 2: Run and confirm failure**

Run: `cd reference-ui && node --experimental-strip-types --test app/draft-status.test.mjs`
Expected: FAIL, module not found.

- [ ] **Step 3: Implement `draft-status.ts`**

- [ ] **Step 4: Stop treating a queued draft as an error** (`research-api.ts`)

Remove the branch that throws on `202` with `state === "drafting"`; return the data. Remove the `" Draft … is saved. Retry with the same inputs to resume."` suffix (the server no longer returns `order_id` on a drafting failure). Add `author?: AuthorState` to the `Procedure` type.

- [ ] **Step 5: Poll and report in `DraftDetail`** (`research-workflows.tsx`)

Read the draft with a `pending` predicate that is true while `draftStatus(...).polling`. While the state is `drafting`, also read `workers` (same polling) and show `draftStatus(data.state, data.author ?? null, workers.connected).text` in an element with `role="status"`. When `canRetry`, show a button `Try drafting again` that POSTs `{}` to `procedure-drafts/<id>/retry` and refreshes. When the draft leaves `drafting`, the existing content appears as it does today.

- [ ] **Step 6: Keep the project view current** (`project-investigations.tsx`)

Give the project inventory read a `pending` predicate that is true while any resource of any experiment has status `drafting`, `open` or `in_progress`, so status labels update without a manual refresh. Replace the fixed label `A worker is drafting your procedure.` for status `drafting` with `Your procedure is queued for drafting.` (the detailed state is shown in the draft view).

- [ ] **Step 7: Composer** (`workspace.tsx`)

Confirm that after a successful investigation response the composer navigates to the new experiment exactly as it does today for other results; remove any handling that existed only for the thrown "Draft … is saved" error.

- [ ] **Step 8: Document** (`reference-ui/README.md`)

In "Start an investigation": drafts are queued and the page updates by itself; a draft shows whether a worker is connected; a draft that fails three times shows the error and **Try drafting again**; `npm start` runs a local worker when a Codex CLI is installed, and a hosted site needs a worker started with `labfactory worker` (link to `lab-factory/docs/hosted.md`). Remove the sentence saying source-authored procedure drafts use the backend's signed-in Codex CLI.

- [ ] **Step 9: Verify**

Run: `cd reference-ui && npm run typecheck && node --experimental-strip-types --test app/*.test.mjs app/review-skills/*.test.mjs`
Expected: typecheck clean; all tests pass.

- [ ] **Step 10: Commit**

```bash
git add reference-ui/app/research-api.ts reference-ui/app/draft-status.ts reference-ui/app/draft-status.test.mjs reference-ui/app/research-workflows.tsx reference-ui/app/project-investigations.tsx reference-ui/app/workspace.tsx reference-ui/app/research-workflows.css reference-ui/README.md
git commit -m "Poll queued drafts and show whether a worker is connected"
```
