# Background worker: no model call inside a web request

## Why

Procedure drafting runs inside the web request. The request holds open for up to fifteen model
calls of two minutes each, needs a Codex CLI on the web server, and on the hosted deployment
(serverless, 60-second limit, no CLI) cannot run at all. Analysis apps and stage plots already wait
for a separate worker, but that worker is a single-pass script started by a macOS timer, the local
launcher only runs it for stage plots, and a worker that dies leaves its job claimed forever.

The target is a hosted service. Work must be queued, done somewhere that can run a model, and
reported back, while the researcher's page updates by itself.

## Decisions already made by the product owner

- **A separate worker over the API.** The web server never runs a model. A worker process on any
  machine with a signed-in Codex CLI and an agent token claims work over HTTPS and submits results.
  It holds no database credentials, and several can run.
- This work goes on its own branch, stacked on the shared reference library change.

## Goals

1. Starting an investigation or answering a draft question returns at once. A procedure that needs
   the source drafter is queued in state `drafting`.
2. One worker command, `labfactory worker`, runs continuously and handles every kind of authored
   work: procedure source drafts, offline analysis apps, stage plots and tabular analyses.
3. A procedure draft is claimed, authored and committed through the authenticated agent API. The
   server re-runs the deterministic checks on what the worker submits.
4. Failure is visible and bounded. A draft that fails three times stops being retried and shows its
   error with a way to try again. A worker that dies loses its claim after a lease expires.
5. The researcher's page polls: a queued or running draft updates without a manual refresh, and
   says honestly whether any worker is connected.
6. Locally, `npm start` runs a worker next to the server when a Codex CLI is available.

## Non-goals

- Calling a model API directly from the server or a serverless function.
- Autoscaling, priorities, or scheduling beyond "oldest first".
- Accounts or per-worker permissions. Any configured agent may claim any job, as today.
- A failed state for analysis apps and stage plots. They keep their statuses; a worker stops
  retrying one after three failures in a run.
- Requeueing tabular work orders automatically. The reviewer's existing requeue action remains.

## Anti-goals

- **No model call in a request.** No route may invoke the Codex worker.
- **No unbounded retries.** A job that keeps failing must not spend model calls in a loop.
- **No unverified drafts.** A worker's submission is committed only if it passes the same
  deterministic checks the in-process drafter applied, and only while that worker holds the lease.
- **No silent waiting.** A queued draft with no worker connected says so.
- **No lost work on the hosted store.** An exception that passes through a nested transaction marks
  the request rollback-only there, so validation happens before any write and no handler swallows an
  error and then reports success.

## Approaches

1. **Queue in the database, claim over the agent API (chosen).** Drafting already has a job row and
   a lease; the agent API already authenticates workers. Add claim, submit and fail operations for
   drafts, and a worker loop that uses them and the existing operations for apps, plots and tabular
   work.
2. A worker with direct database access. Rejected by the product owner: database credentials on
   worker machines, and unsuitable for the Vercel Blob backend.
3. A background thread in the web server. Rejected: it cannot exist on the serverless deployment.

## Design

**Draft jobs.** `source_drafter` is split into the four steps it already performs: claim a job
(lease), author (model calls, no store), commit, and fail. `complete` remains as their in-process
composition. A new table records attempts and the last error per order. Three failed attempts stop
further claims until a reviewer resets it.

**Agent API.** Three MCP tools beside the existing four: `claim_procedure_draft`,
`submit_procedure_draft`, `fail_procedure_draft`. The claim returns the pinned lab and experiment
(including pinned library documents), the drafting context and a lease token. The submit carries the
candidate, the decision plan and the review reports; the server checks the lease and re-runs the
deterministic checks before writing.

**Worker presence.** Claiming a draft records a heartbeat for that agent (written at most once a
minute). A worker is "connected" if it checked in during the last five minutes. The drafter is
"available" when a worker is connected; this replaces the check for a Codex CLI on the server, and
keeps the reference library rule that an order whose only documents are pinned library text gets an
immediate question when no drafter is available.

**Routes.** `POST /api/investigations`, `POST /api/procedure-drafts` and its `/answers` return
immediately; a queued draft is `202` with state `drafting`. Draft detail reports the author state
(`queued`, `running`, `failed`) with the error and attempts. `POST /api/procedure-drafts/{id}/retry`
resets a failed draft. `GET /api/workers` lists connected workers.

**Leases for analysis requests.** A claim on an offline app or stage plot expires after thirty
minutes; another worker may then take it over.

**Worker.** `labfactory worker --url … --worker … --token-file …` loops: claim and author one draft
if any, then process eligible analysis work, then sleep. Errors are logged and never stop the loop.
`--once` makes a single pass. The local launcher gains `--worker` (and `npm start` passes it), which
runs the same loop against the local server when a Codex CLI is installed.

**Workspace.** The API helper returns a queued draft instead of throwing. The draft view polls while
drafting and shows one of: queued, queued with no worker connected, drafting, or failed with a
retry button.

## Left to the builder

Helper names inside modules, test structure, log wording, and styling within the existing
stylesheets.
