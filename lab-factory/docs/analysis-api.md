# General analysis API

Drift plots have a conversational intake and accept run files locally in the finished app. See the [drift plot workflow](drift-plots.md) and the [research workflows that informed it](research-analysis-workflows.md).

One work order pins an uploaded protocol, a column mapping, optional reference-library editions, units, standards and the original batch of readings. The browser and CLI read the same simulated datasets. Caffeine uses integrated HPLC peak areas. Density uses net mass and measured volume. The original `examples/tabular` path links to the [shared example files](../public/examples/tabular/).

## Try the hosted service

Run these commands from `lab-factory/`. The client connects to the public demo without a reviewer name, password or cookie. Anyone with the URL can download uploaded files, inspect control reports, approve or reject submissions, and run released analyses. Use the simulated datasets below or other data you can share publicly.

```sh
uv sync --locked
uv run --locked python examples/analysis_client.py create --example caffeine
uv run --locked python examples/analysis_client.py create --example density
uv run --locked python examples/analysis_client.py list
```

Set `order` to a returned ID. When the status is `in_review`, inspect the source, authored tests, artifact digest, and blind-control report. After reviewing the result you can approve the exact submission and run its original batch.

```sh
order=WO-N
uv run --locked python examples/analysis_client.py show "$order"
uv run --locked python examples/analysis_client.py approve "$order" --submission 1
uv run --locked python examples/analysis_client.py run "$order" --submission 1
```

For your own experiment, use `create --config mapping.json --protocol protocol.md --csv readings.csv --control certificate.json`. The config contains `objective`, `unit`, `mapping` and `range_gate`. The certificate contains numeric `expected` and `tolerance` on the reported sample basis. For a new batch use `run "$order" --submission 1 --csv next.csv --control next-certificate.json`.

## HTTP contract

### Starting from a research request

A researcher can ask “Build me an app that reports this stage's displacement from our project origin,” select a saved experiment, and choose the lab and project documents the author may read. In the portal, use **New analysis → Research experiment**. The assigned instruments, their models, firmware, notes, commands and limits come from the lab record. The experiment supplies the project title and goal. Selected manuals and SOPs supply the acquisition and reporting conventions. Only the assigned instruments and explicitly selected documents enter the research context.

For API and CLI clients, add this field to the ordinary request or config:

```json
{
  "research_context": {
    "experiment_id": "drift",
    "lab_document_ids": ["export"],
    "experiment_document_ids": ["origin"]
  }
}
```

The only required field inside `research_context` is `experiment_id`. Supply optional positive `lab_revision` and `experiment_revision` for archived acquisitions. Otherwise creation pins the latest revisions in the same transaction as the order. A repeated request ID reuses the original pins. With a saved experiment you can omit both `protocol_name` and `protocol` (CLI: omit `--protocol`). The author can work from the saved evidence or ask about a consequential gap. A run receipt identifies the source lab and experiment by ID, revision and digest.

| Context the researcher or lab provides | Decision it supports |
| --- | --- |
| Objective, intended user, output and reporting convention | Whether the requested deliverable is a scalar result, a plot, a report or an interactive tool, and what decision it must support |
| Assigned instrument, firmware and acquisition mode | What the exported reading measures, its units, and corrections the instrument already applied |
| Project method, calibration, baseline and exclusions | Which conversions to apply, in what order, and when a result should be withheld |
| Data layout, units, standards and row roles | How to map the file into observations and handle independent controls |
| Available software and required output language | Which supported profile can implement the method in the lab's environment |
| Independent expected results and tolerances | How the reviewer verifies a candidate while keeping its author blind |

The current execution contract handles one tabular reading at a time. Intake still requires a CSV, mapping, result unit and control certificate. Keep private sample values and control targets out of the selected instrument notes, documents and research objective. An instrument capability establishes what the device can do. Its recorded acquisition mode establishes what happened in a particular run.

Send JSON writes with the lab’s origin in the `Origin` header and `Content-Type: application/json`. A public deployment identifies itself with `"access_mode": "public"` at `GET /api/session`. Send reviewer requests directly. All public decisions use the same reviewer identity.

Other deployments require named reviewer sign-in by default. There, use `POST /api/login` with `name` and `password` and keep the session cookie. To use the example client against a named deployment, pass `--url https://your-lab.example` before the command. Set `LAB_FACTORY_REVIEWER` or enter the reviewer name at its prompt. The client prompts for the password or reads the file named in `LAB_FACTORY_REVIEWER_PASSWORD_FILE`, and signs out after each command.

| Method and path | Request or result |
| --- | --- |
| `GET /api/analysis/experiments` | Lists saved experiment and lab revisions, assigned instrument IDs and selectable document titles for the reviewer. |
| `POST /api/analysis/orders` | Send `objective, protocol_name, protocol, csv_name, csv, mapping, unit, control_expected, control_tolerance`. Optional `range_gate` (defaults true), `reference_ids` and a UUID `request_id`. Returns an open order ID. Reuse a request ID with the identical upload to retry creation. |
| `GET /api/analysis` | Lists general analysis orders and the available language profiles, including each verifier identifier and source contract. |
| `GET /api/analysis/orders/{id}` | Returns the numbered submissions, exact source and tests, numerical control reports, approval history and run receipts. |
| `GET /api/analysis/orders/{id}/uploads/protocol`, `.../uploads/readings` | Downloads the original UTF-8 protocol or CSV. |
| `POST /api/analysis/orders/{id}/control` | After a used control and a failed or rejected submission, provide a fresh `signal, factor, expected, tolerance` before another blind verification. |
| `POST /api/orders/{id}/approve` or `.../reject` | Send a positive integer `submission`; rejection also requires `reason`. Approval binds the reviewed artifact digest. |
| `POST /api/analysis/orders/{id}/runs` | Send `submission` for the original batch. For a new batch also send `csv_name, csv, control_expected, control_tolerance`. The same released program receives the new standards. |
| `GET /api/analysis/orders/{id}/runs/{run_id}/readings` | Downloads the CSV for a saved run. |

The intake accepts UTF-8 TXT/Markdown protocols and rectangular CSVs with unique headers and IDs. Map `id,role,signal` to the uploaded column names, and optionally `known,factor`. CSV roles are `standard`, `control`, and `unknown`. Enter known values on standard rows only. Each batch requires one control and at least one unknown. A missing factor mapping uses 1, so identify any required dilution or volume explicitly. The result unit and sample basis apply to the expected control value and its absolute tolerance. With the range gate enabled, at least two distinct standard signals are required and every evaluated signal must be within their interval. The direct-density example switches this gate off.

## What the verifier establishes

### Language constraints

Set `allowed_languages` on the create request to a nonempty list of supported names in preference order. The CLI accepts repeated flags, for example `create --example temperature --language matlab --language python`. Omit the field to use the original Python contract. The order pins the language choices and verifier identifiers alongside the mapping and protocol. The worker receives the permitted profiles and chooses the first one that can express the method. It can ask for clarification when the profiles cannot meet the requirements. A submission with a missing or disallowed language fails before the blind attempt.

| Output | Supported calculations | Verification |
| --- | --- | --- |
| Python (`python`) | Local assignments, scalar math, regression, reductions and interpolation with the host helpers | Lab Factory bounded Python evaluator |
| MATLAB (`matlab`) | A three-line `analyze.m` function with one scalar assignment. Supports arithmetic, elementary functions and linear `interp1` over the batch standards. | Lab Factory interprets the supported MATLAB expression using the same numerical verifier. Native MATLAB and toolbox execution require a separate runner. |

The reviewer sees the submitted source and chosen language. Runs of explicitly constrained orders record the verifier on the control report. Unknown language names fail at intake.

### Temperature example

The `temperature` example uses a sensor calibration table with different slopes between successive standards. Try `create --example temperature` against a backend running this version. For this protocol the author can generate `return interpolate(standards, signal)`. The helper returns the reference temperature at an exact match and interpolates between adjacent voltages elsewhere in the interval. It requires at least two standards with unique signals and withholds values outside their range, even when the general range gate is disabled.

The Mac worker reads the disclosed protocol, mapping, standards, result unit and selected references through the existing four MCP tools. It writes a numerical Python function plus its explanation and tests. The host interprets a bounded arithmetic subset of Python with helpers for regression, reductions and scalar math. The execution environment supplies one anonymous signal and row factor at a time. The MCP author context omits the raw CSV, sample IDs, unknown readings, control readings and certificate values. Keep expected answers out of the uploaded protocol, objective and references. In the public demo anyone can use the reviewer API to download the CSV, inspect a completed control report, or replace an eligible used control. Keeping the check blind relies on the author using only the MCP interface.

Public test failures can be repaired with the same sealed control. Once a candidate reaches the blind check, its number, source digest, and control edition identify the attempt. The worker receives the decision, and the reviewer sees the assigned value, prediction, absolute error, tolerance and unit. Each new batch has its own control. A failed control withholds all unknowns. An individual out-of-range reading withholds that sample. Passing a simulated control tests the calculation at that point; physical instrument performance requires separate measurements.

## Background author on the lab Mac

The Vercel service retains the orders. The user-selected author uses the existing local Codex sign-in and a dedicated MCP worker token. From a committed release on macOS, install it as the signed-in user's background job:

```sh
python3 scripts/install_analysis_worker.py --url https://neal-lab-factory.vercel.app/mcp \
  --worker lab-agent --token-file "$HOME/.config/labfactory/neal-lab-factory/agent-token"
launchctl print "gui/$(id -u)/com.labfactory.analysis-author"
```

It checks the queue at login and every 90 seconds while the Mac is awake and online. An interrupted claim can be resumed by the same worker. The installed worker uses a version-specific Python environment under `~/.local/share/labfactory/analysis-worker/`. Its logs are in the `logs/` subdirectory. An explicit `needs_input` stops that order for reviewer attention. Correct incomplete inputs by creating a new order with a revised protocol or mapping. To process one order manually, run `python -m labfactory.tabular_worker --url URL/mcp --worker NAME --token-file PATH --order WO-N` in the project environment.
