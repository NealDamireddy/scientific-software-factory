# Drift plots from a research request

Open **Analysis → Request a drift plot**. Select a saved experiment and the lab or project documents its author should read, or use the archived Stage alignment example. Describe the comparison in your own words. The server pins the selected records when the request is created. The example offers four simulated configurations from the earlier stage evaluation. None represents a measured run.

The signed-in Codex worker reads that context and the conversation over MCP. It can ask more than one round of questions. Reply in plain English. A shared setting can apply to all future files, or the researcher can specify different configurations and time sources for individual filenames. Once the recipe passes the structural and numerical-parameter checks, the portal offers an offline HTML app and its SHA-256 digest. “App ready” identifies a downloadable artifact. Scientific sign-off and validation against the actual instrument data remain the researcher's responsibility.

### Run it locally

From this Python project, start the portal and keep the process running:

```sh
.venv/bin/python scripts/serve_portal.py --port 8432 --drift-worker
```

The local reviewer uses the existing loopback demo mode. The worker uses the local Codex CLI sign-in and a process-scoped MCP credential. Requests persist in the portal database across restarts. Hosted deployments can use the existing Mac queue worker after installing this backend version. No public deployment is required for the local workflow.

### What the finished app records

Each local CSV supplies one run. The app validates the named columns, filters rows using the confirmed measurement role, converts position to millimetres, and subtracts the assigned project origin. It overlays independent traces. Elapsed time starts at the first included measurement of each run. Numeric timestamps must increase. Fixed intervals and acquisition order count intervening original data rows, including excluded controls. Absolute calendar-time alignment, drift-rate fitting and pass/fail stability thresholds require additional scientific choices and are outside this renderer.

**Save plot PNG** exports the figure with axes and a run legend. **Save run record and plotted coordinates** exports a JSON record with the source filenames and byte hashes, the selected recipe per file, original row indices, plotted coordinates, pinned project context and the clarification history. The record accompanies the original files and downloaded app when sharing a result. Measurements stay in the browser.

### Backend contract

| Request | Purpose |
| --- | --- |
| `POST /api/analysis/drift` | Send `request_id` (UUID), `objective` and `project`. Use `"stage-example"` or the saved experiment selection object documented in the analysis API. An identical retry returns the same ID. |
| `GET /api/analysis/drift` or `GET /api/analysis/drift/{id}` | List requests or inspect a request, its pinned snapshots, state, turn number and history. |
| `POST /api/analysis/drift/{id}/answers` | Send the current question's `turn` and an `answer`. An identical reply by the same reviewer is idempotent. A conflicting stale reply is rejected. |
| `GET /api/analysis/drift/{id}/app` | Download the exact stored app after the worker finishes. |

Reviewer writes use the existing session and same-origin checks. The worker uses the existing list, context, claim and submit MCP tools. It submits a question or a declarative recipe for a numbered turn. The host validates the recipe and embeds it as data in a versioned renderer derived from the earlier worker-authored plotter. This keeps file handling, coordinate transforms and provenance export consistent across generated apps.
