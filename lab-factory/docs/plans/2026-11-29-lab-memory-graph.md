# Lab Memory Graph Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every registered lab a persistent memory graph built from what already happens in Lab Factory (releases, rejections, runs) plus light manual capture. Observed items are promoted to verified by a lab steward, and work from other projects in the same lab can be reused, with warnings when the lab's instruments or calibrations have changed since its release.

**Architecture:** New tables live in the existing `Store` database (SQLite locally, Turso hosted). `memory.py` owns the nodes, edges, stewards, manual capture and promotion. `memory_capture.py` hooks into existing write paths. `memory_reuse.py` computes warnings and decisions and widens the candidates an investigation can pick. `memory_read.py` serves reads. `memory_import.py` wraps the open-source readers allotropy and rainbow-api. All of this is exposed over HTTP, the CLI, MCP and a portal panel.

**Tech Stack:** Python ≥ 3.11, sqlite3/Turso, Starlette, MCP SDK (FastMCP), pytest, allotropy (MIT), rainbow-api (LGPL-3.0), vanilla JS portal, Playwright (integrated tests).

**Spec:** `lab-factory/docs/specs/2026-11-29-lab-memory-graph-design.md`. Read it first, especially "Decided by the product owner" and "Calls made after the builder check".

All paths below are relative to `lab-factory/` unless they start with `/`. Run tests with `uv run --locked pytest tests -q` from `lab-factory/`. The baseline is 470 passed.

## Global Constraints

- Python `>=3.11`. Standard SQLite only (recursive CTEs are allowed); no extensions. Everything must work on Turso.
- Existing databases upgrade in place through `Store._SCHEMA` and `_initialize_schema`. Every existing test keeps passing.
- Memory is append-only. Promote, dismiss, retire and reuse decisions are new rows; nothing is updated or deleted.
- Observed items never reach drafting context or checks. Only verified notes and conventions become lab `note` documents with the id prefix `memory:`.
- Shared labs keep memory per project, with no cross-project reuse. These are `research-workspace`, `tabular-workspace`, any `reference-lab-<64 hex>`, and the labs that own `b12_service.EXPERIMENT_ID` or `honey_service.EXPERIMENT_ID`.
- Calibrations are informational. They never change B12, honey or tabular computation and never withhold results.
- Importer dependencies are optional (`labfactory[importers]`) and must not enter the hosted (Vercel) function bundle. Without them, importer calls fail with `LabMemoryError("Install labfactory[importers] to import instrument files.")`.
- Every node returned to a reader carries `verified: bool`. Observed, dismissed and retired nodes carry `label: "Not verified by a lab steward"`.
- Capture hooks run inside the existing transaction. A hook must never make an existing approve, reject, run or app-ready call fail because a project or lab can't be resolved; in that case it falls back to the order's pinned lab.

## Review Focus

1. **A full-lab write after promotion.** The tabular intake, honey orders, `PUT /api/context/lab` and the CLI `lab put` all write whole labs. They must not drop `memory:` notes, and `first_draft` inline-context comparison must not start failing. Tests: Task 2 `test_put_lab_preserves_memory_notes` and `test_first_draft_inline_lab_ignores_memory_notes`.
2. **Projects in the shared `research-workspace`.** Cross-project candidates must be empty even when two projects share that lab. Test: Task 6 `test_shared_workspace_projects_do_not_share`.
3. **A steward allows reuse, then the instrument changes again.** The state must go back to `needs_decision`. Test: Task 6 `test_allow_expires_when_warnings_change`.
4. **A hostile or oversized import zip** (path traversal, an absolute path, uncompressed size over 50 MB, more than one `.D`). It must be rejected with `ContextError` before rainbow runs. Test: Task 10 `test_zip_rejects_unsafe_members`.
5. **Upgrading a database that already has releases, rejections and runs.** Memory must be backfilled once, and opening it again must not duplicate anything. Test: Task 5 `test_backfill_is_idempotent_on_reopen`.

---

### Task 1: Memory schema, nodes, edges and stewards

**Files:**
- Create: `src/labfactory/memory.py`
- Modify: `src/labfactory/store.py` (add entries to `_SCHEMA`)
- Test: `tests/test_memory.py`

**Interfaces:**
- Produces in `memory.py`:
  - `class LabMemoryError(WorkOrderError)` and `class NotSteward(LabMemoryError)`
  - `NODE_KINDS = ("instrument","protocol","application","run","calibration","note","maintenance","convention","person")`
  - `EDGE_KINDS = ("uses_instrument","ran","calibrated_with","calibrates","about","supersedes","derived_from","performed_by","in_project")`
  - `NOTE_TYPES = ("correction","deviation","failure","general")`
  - `PROMOTABLE = ("note","convention","calibration","maintenance","run")`
  - `node_id(lab_id: str, kind: str, source_kind: str, source_ref: str) -> str`, returning `"mem-" + canonical_digest([lab_id, kind, source_kind, source_ref])[:24]`
  - `add_node(db, *, lab_id, kind, body: dict, actor: str, source_kind: str, source_ref: str, ref: str | None = None, project_id: str | None = None, source_digest: str | None = None) -> str`: `INSERT OR IGNORE`, returns the id
  - `link(db, src: str, dst: str, kind: str, ref: str = "") -> None`: `INSERT OR IGNORE`
  - `status(db, node: str) -> str`: the latest `memory_reviews.decision`, otherwise `"observed"`
  - `get_node(db, node: str) -> dict` with keys `id, lab_id, kind, ref, project_id, source{kind,ref,digest}, body, actor, created_at, status, verified`, plus `label` when not verified. Raises `NotFound` if missing.
  - `instrument_node(db, lab_id: str, instrument_id: str) -> str`, using source_kind `"lab"`, source_ref = instrument id, ref = instrument id
  - `is_shared_lab(store, lab_id: str) -> bool` (rule in Global Constraints)
  - `stewards(db, lab_id) -> list[str]`, `require_steward(db, lab_id, person) -> None` (raises `NotSteward`), `add_steward(store, lab_id, person, actor) -> dict`
- Tables (exact columns; the builder chooses the indexes):
  - `memory_nodes(id TEXT PK, lab_id, kind CHECK in NODE_KINDS, ref, project_id, source_kind NOT NULL, source_ref NOT NULL, source_digest, body TEXT NOT NULL, actor NOT NULL, created_at DEFAULT CURRENT_TIMESTAMP)`
  - `memory_edges(src REFERENCES memory_nodes(id), dst REFERENCES memory_nodes(id), kind CHECK in EDGE_KINDS, ref TEXT NOT NULL DEFAULT '', created_at, PK(src,dst,kind,ref))`
  - `memory_reviews(id INTEGER PK, node_id REFERENCES memory_nodes(id), decision CHECK in ('verified','dismissed','retired'), actor, note TEXT NOT NULL DEFAULT '', lab_revision INTEGER, at DEFAULT CURRENT_TIMESTAMP)`
  - `memory_stewards(lab_id, person, added_by, at, PK(lab_id, person))`
  - `memory_release_basis(resource_id, submission INTEGER, instrument_id, instrument_digest, calibration_node, recorded_at DEFAULT CURRENT_TIMESTAMP, PK(resource_id, instrument_id))`
  - `memory_reuse_decisions(id INTEGER PK, resource_id, target_project, decision CHECK in ('allow','deny'), warnings_digest, actor, note, at)`
  - `memory_reuse_requests(resource_id, target_project, requested_by, at, PK(resource_id, target_project))`
  - `memory_files(digest TEXT PK, name, size INTEGER, data BLOB NOT NULL)`

- [ ] **Step 1: Write failing tests** in `tests/test_memory.py`:
  - `test_add_node_is_idempotent`: two identical `add_node` calls return the same id and leave one row.
  - `test_new_node_is_observed_and_labeled`: `get_node(...)["status"] == "observed"`, `verified is False`, and `label == "Not verified by a lab steward"`.
  - `test_link_rejects_unknown_kind`: raises `sqlite3.IntegrityError`.
  - `test_first_steward_bootstraps_then_only_stewards_add`: add `"Ada"` with actor `"Ada"`, which succeeds with no existing steward. Then `add_steward(store, lab, "Bo", actor="Eve")` raises `NotSteward`, and actor `"Ada"` succeeds.
  - `test_add_steward_requires_registered_lab`: raises `NotFound`.
  - `test_shared_labs`: `is_shared_lab` is True for `research-workspace` and `tabular-workspace`, and False for the `uvvis-lab.json` lab id.
  - `test_existing_database_gains_memory_tables`: open a Store, `DROP` all `memory_*` tables, reopen, and `memory_nodes` exists.
- [ ] **Step 2:** Run `uv run --locked pytest tests/test_memory.py -q` and expect FAIL (import error).
- [ ] **Step 3:** Implement the tables in `store._SCHEMA` and the interfaces above in `memory.py`.
- [ ] **Step 4:** Run `tests/test_memory.py`, then the full suite. Expect PASS, 470 + new.
- [ ] **Step 5:** Commit `feat(memory): add lab memory schema, nodes and stewards`.

### Task 2: Manual capture, promotion and preserved verified notes

**Files:**
- Modify: `src/labfactory/memory.py`, `src/labfactory/store.py` (`put_lab`), `src/labfactory/first_draft.py:171-178`
- Test: `tests/test_memory.py`

**Interfaces:**
- Consumes: Task 1.
- Produces in `memory.py`:
  - `add_note(store, lab_id, actor, text, note_type="general", about: tuple[str, ...] = ()) -> dict`: a `note` node with `about` edges to each node id. Every `about` id must exist in the same lab (`ContextError` otherwise).
  - `add_convention(store, lab_id, actor, text) -> dict`
  - `add_maintenance(store, lab_id, instrument_id, actor, text, event="maintenance" | "incident", occurred_at: str | None = None) -> dict`: an `about` edge to the instrument node
  - `add_calibration(store, lab_id, instrument_id, actor, calibration: dict) -> dict`, where `calibration` is `{performed_at: ISO date (required), performed_by: str (required), curve: dict (required), valid_range?: {min, max, unit}, standard?: {name, lot, expires: ISO date}}`. Adds a `calibrates` edge to the instrument node. Unknown keys raise `ContextError`.
  - Text fields are 1–4000 printable characters. The instrument must exist in the lab's latest revision. `source_kind` is `"manual"` and `source_ref` is a fresh `uuid4().hex`.
  - `promote(store, node, actor, note="") -> dict`, `dismiss(store, node, actor, reason) -> dict`, `retire(store, node, actor, reason) -> dict`. All three require a steward of the node's lab. They return `get_node`.
    - promote: only an `observed` node of a `PROMOTABLE` kind.
    - dismiss: only `observed`.
    - retire: only `verified`.
    - `reason` must be non-empty.
  - Promoting a `note` or `convention` appends a lab revision with `Document(id=f"memory:{node}", kind="note", title=f"Lab {'convention' if convention else 'note'}: {text[:60]}", source=f"Lab memory · verified by {actor}", text=text)` and stores that revision number in `memory_reviews.lab_revision`. Retiring one appends a revision without that document.
  - `current_calibration(db, lab_id, instrument_id) -> str | None`: the most recently verified calibration node for the instrument that is not retired.
- `Store.put_lab(self, lab, *, preserve_memory: bool = True) -> Revision`: when `preserve_memory` is set, any `memory:` documents in the latest stored revision that are missing from `lab` are appended before validation. `retire` calls it with `preserve_memory=False`.
- `first_draft` inline comparison: compare the stored lab with its `memory:` documents removed against the incoming lab with its `memory:` documents removed.

- [ ] **Step 1: Write failing tests:**
  - `test_add_calibration_validates_fields`: missing `performed_at` raises `ContextError`, and so does an unknown instrument.
  - `test_note_about_other_lab_node_rejected`
  - `test_promote_note_adds_citable_lab_document`: after promote, `store.get_lab(lab)[0].document("memory:"+id).kind == "note"` and the revision number increases by 1.
  - `test_non_steward_cannot_promote`
  - `test_dismiss_only_observed_and_retire_only_verified`
  - `test_retire_note_removes_document_but_old_revision_keeps_it`
  - `test_current_calibration_follows_latest_verified`
  - `test_put_lab_preserves_memory_notes`: promote a note, then `store.put_lab(<original lab without it>)`; the latest revision still has `memory:<id>`.
  - `test_first_draft_inline_lab_ignores_memory_notes`: start `first_draft` with an inline lab equal to the pre-promotion lab. It must not raise "already exists with different content". Copy the setup from `tests/test_first_draft.py`.
- [ ] **Step 2:** Run the tests and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `tests/test_memory.py tests/test_first_draft.py tests/test_context.py`, then the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): manual capture, steward promotion and preserved lab notes`.

### Task 3: Capture releases, rejections, supersession and ready apps

**Files:**
- Create: `src/labfactory/memory_capture.py`
- Modify: `src/labfactory/workorders.py` (`approve`, `reject`), `src/labfactory/procedure_drafts.py` (the `INSERT INTO procedure_drafts`), `src/labfactory/analysis_requests.py` (after the `UPDATE drift_requests` when `state == "ready"`)
- Test: `tests/test_memory_capture.py`

**Interfaces:**
- Consumes: Tasks 1–2 (`add_node`, `link`, `instrument_node`, `current_calibration`).
- Produces in `memory_capture.py`:
  - `project_for_experiment(db, experiment_id) -> str | None`: the `project_id` from `research_investigations.context_id`. Otherwise the id itself, if it is a non-generated root experiment (`experiment_catalog.is_generated` is False and it isn't an investigation child). Otherwise None.
  - `project_for_order(store, order) -> str | None`. Tries in order: tabular intake `profile.project.id`, `profile.research_context.experiment.id` (resolved through `project_for_experiment`), `research_app_projects`, then `project_for_experiment(order.experiment_id)`.
  - `memory_lab(store, project: str | None, fallback_lab: str) -> str`: the project root experiment's `lab_id`, or the fallback.
  - `resource_node(store, resource_id: str) -> str`: creates or returns the `protocol` node (for `procedure`/`run_plan` orders) or the `application` node (for `analysis_app` orders or `APP-`/`PLOT-` drift requests). `source_kind` is `"work_order"` or `"drift_request"`, `source_ref`/`ref` is the resource id, `body` is `{title, resource_kind}`, and `project_id` is set.
  - `on_release(store, order, submission: int) -> None`: calls `resource_node`. For each instrument it writes `uses_instrument` edges and a `memory_release_basis` row: `instrument_digest = canonical_digest(to_dict(instrument))`, and `calibration_node = current_calibration(...)`.
    - The instruments are the pinned experiment's `instrument_ids` in the pinned lab revision.
    - If the pinned lab isn't the memory lab, use the project root experiment's `instrument_ids` in the memory lab's latest revision instead.
  - `on_rejection(store, order, submission, person, reason) -> None`: a `note` with `note_type="correction"`, `body.text=reason`, `source_kind="rejection"`, `source_ref=f"{order.id}#{submission}"`, and an `about` edge to `resource_node`.
  - `on_supersede(db_store, previous_order, new_order) -> None`: a `supersedes` edge from the new resource node to the previous one.
  - `on_app_ready(store, request_id) -> None`: like `on_release`, with `submission=None`. Instruments come from `contexts[*].experiment.instrument_ids`, plus the lab from each context. The builder reads `analysis_requests.create` for the shape.

- [ ] **Step 1: Write failing tests** (use the `WorkOrders` and `ARTIFACT_EXAMPLES` flow from `tests/test_workorders.py`):
  - `test_approve_records_protocol_node_and_release_basis`: one basis row per experiment instrument, whose digest equals the canonical digest of the instrument's dict.
  - `test_reject_records_observed_correction`: the note body text equals the reason, status is observed, and there's an `about` edge to the protocol node.
  - `test_tabular_order_memory_lab_comes_from_project`: a tabular order whose profile names a project in the uvvis lab gets its nodes in that lab, not `tabular-workspace`.
  - `test_unresolvable_project_falls_back_to_pinned_lab`
  - `test_superseded_procedure_links_supersedes`
  - `test_ready_app_records_application_node`: follow `tests/test_offline_apps.py` or `tests/test_analysis_context.py` to reach `ready`.
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement and add the four hook calls (lazy import of `memory_capture` inside the functions, to avoid import cycles).
- [ ] **Step 4:** Run the new tests, then the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): capture releases, corrections, lineage and ready apps`.

### Task 4: Capture run outcomes and seed the B12 calibration

**Files:**
- Modify: `src/labfactory/memory_capture.py`, `src/labfactory/b12_service.py:190`, `src/labfactory/tabular_service.py:534`, `src/labfactory/honey_service.py:136`
- Test: `tests/test_memory_capture.py`

**Interfaces:**
- Consumes: Task 3 (`resource_node`, `memory_lab`, `project_for_order`).
- Produces: `on_run(store, source_kind: "b12_result" | "tabular_run" | "honey_run", run_ref: str, receipt: dict) -> str` (run node id).
  - `body`: `{outcome: "estimated" | "withheld", unit, results, work_order_id, submission, actor, approved_by, data_digest}`.
    - `outcome`: tabular uses `receipt["status"]`. B12 and honey use `"estimated"` when the receipt's result value is not None, otherwise `"withheld"`; the builder reads each receipt.
    - `data_digest`: `readings_digest` or `csv_digest`.
  - Edges: `ran` to `resource_node(receipt["work_order_id"])`, and `uses_instrument` to the release basis instruments.
  - For B12: `calibrated_with` to a seeded calibration node. That node has `source_kind="builtin"`, `source_ref=CALIBRATION["id"]`, and `body` = `b12_analysis.CALIBRATION` plus `{instrument_id: <B12 experiment's first instrument>}`, and it stays observed.
  - For the others: `calibrated_with` to `current_calibration` of each instrument, when there is one.

- [ ] **Step 1: Write failing tests:**
  - `test_b12_run_links_seeded_calibration_and_outcome`: reuse the flow from `tests/test_b12_service.py`. Outcome is `"estimated"`, and the run is linked to the calibration whose source_ref is `"b12-sim-550-v1"`.
  - `test_tabular_withheld_run_records_withheld`: use an out-of-range CSV per `tests/test_tabular_service.py`.
  - `test_honey_run_records_run_node`
  - `test_run_capture_does_not_change_receipt`: the receipt JSON is byte-identical with and without memory (compare against the expected fields in the existing tests).
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement and add the three hook calls right after each `INSERT`.
- [ ] **Step 4:** Run the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): record run outcomes and calibrations used`.

### Task 5: Backfill existing databases

**Files:**
- Modify: `src/labfactory/memory_capture.py`, `src/labfactory/store.py` (`_initialize_schema`)
- Test: `tests/test_memory_capture.py`

**Interfaces:**
- Produces: `backfill(store) -> dict`, which returns counts `{releases, rejections, supersessions, apps, runs}`. It replays `on_release` for released orders (taking the submission from `released_submission`), `on_rejection` for `events.event='rejected'`, `on_supersede`, `on_app_ready` for `drift_requests.status='ready'`, and `on_run` for each `b12_results`, `tabular_runs` and `honey_runs` row. It is idempotent because node ids are deterministic and every insert is `OR IGNORE`.
- `_initialize_schema` calls `backfill` (lazy import) inside its transaction only when `memory_nodes` wasn't in `existing`.

- [ ] **Step 1: Write failing tests:**
  - `test_backfill_builds_memory_from_history`: create a release, a rejection and a B12 run; drop the `memory_*` tables; reopen. The protocol, correction and run nodes exist.
  - `test_backfill_is_idempotent_on_reopen`: reopen twice and the row counts are unchanged.
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): backfill memory when upgrading a database`.

### Task 6: Reuse warnings, steward decisions and cross-project candidates

**Files:**
- Create: `src/labfactory/memory_reuse.py`
- Modify: `src/labfactory/investigations.py` (`resolve`, right after `assets = _current_project_resources(all_assets)`, and before anything is created once `picked` is final)
- Test: `tests/test_memory_reuse.py`

**Interfaces:**
- Consumes: Tasks 1–5, and `investigations.resources(store, project)`.
- Produces in `memory_reuse.py`:
  - `warnings_for(store, resource_id) -> list[dict]`. Each item is `{code, instrument_id?, detail}`, with `code` one of:
    - `instrument_changed`: the digest in the memory lab's latest revision differs from the basis, or the instrument was removed.
    - `maintenance`: a maintenance node about the instrument was created after `recorded_at`, unless it was dismissed.
    - `calibration_changed`: `current_calibration` differs from the basis `calibration_node`.
    - `lot_expired`: the current calibration's `standard.expires` is earlier than today's UTC date.
    - `retired_note`: the released artifact cites `memory:<id>` and that node is retired.
    - Sorted by `(code, instrument_id)`.
  - `warnings_digest(warnings) -> str` (`canonical_digest`).
  - `reuse_state(db, resource_id, target_project, warnings) -> "allowed" | "needs_decision" | "denied"`. No warnings gives `allowed`. Otherwise the latest decision decides: `deny` gives `denied`; `allow` with the same digest gives `allowed`; anything else gives `needs_decision`.
  - `decide_reuse(store, resource_id, target_project, actor, decision: "allow" | "deny", note: str) -> dict`. The actor must be a steward of the target project's memory lab, and the resource's memory lab must match it. It stores the current warnings digest.
  - `cross_project_candidates(store, project) -> list[dict]`. Returns `[]` if the project's memory lab is shared. Otherwise it collects the `resources()` of every other non-generated root project in the same lab, keeping `procedure` items with status `released` and `app` items with status `ready` or `released`. Each item is extended with `origin_project`, `warnings` and `reuse`, and `denied` items are dropped.
  - `request_decision(db, resource_id, target_project, actor) -> None`: `INSERT OR IGNORE` into `memory_reuse_requests`.
- In `investigations.resolve`:
  - Append the cross-project candidates to `assets`.
  - If any `picked` item has `reuse == "needs_decision"`, call `request_decision`, then return before caching:

    `{"needs_decision": [{"id", "kind", "title", "origin_project", "warnings"}], "message": "A lab steward must decide whether this work from another project can be reused here."}`
  - Selected cross-project items keep `origin_project` in the result.

- [ ] **Step 1: Write failing tests.** The setup is a non-shared lab from `uvvis-lab.json` with two projects registered via `investigations.register`, and a procedure released in project A through the WorkOrders flow.
  - `test_clean_candidate_is_offered_and_allowed`: `cross_project_candidates(store, B)` holds A's procedure with `reuse == "allowed"`.
  - `test_firmware_change_warns_and_needs_decision`: `put_lab` with the instrument's `firmware` changed gives `instrument_changed` and `needs_decision`.
  - `test_maintenance_and_calibration_warnings`
  - `test_expired_lot_warns`
  - `test_allow_expires_when_warnings_change`: allow, then add maintenance; the state is back to `needs_decision`.
  - `test_deny_drops_candidate`
  - `test_non_steward_cannot_decide`
  - `test_shared_workspace_projects_do_not_share`: two projects registered without a lab; candidates are `[]`.
  - `test_investigation_waits_for_steward`: `investigations.resolve` with an objective matching A's procedure title, after a firmware change. It returns `needs_decision`, nothing is cached in `research_investigations`, and a `memory_reuse_requests` row exists.
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `tests/test_investigations.py tests/test_memory_reuse.py`, then the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): reuse work across projects with steward-gated warnings`.

### Task 7: Read queries (overview, node detail, outcomes, steward queue)

**Files:**
- Create: `src/labfactory/memory_read.py`
- Test: `tests/test_memory_read.py`

**Interfaces:**
- Consumes: Tasks 1–6.
- Produces:
  - `overview(store, lab_id) -> dict` with keys:
    - `{lab_id, lab_name, shared, stewards, counts: {kind: {status: n}}}`
    - `instruments: [{id, name, model, node_id, current_calibration, runs, estimated, withheld, verified_notes, observed_notes}]`
    - `conventions: [verified convention nodes]`
  - `node_detail(store, node, depth: int = 1) -> dict` returning `{node, edges: [{kind, direction: "out" | "in", node}], outcomes?}`. `depth` is clamped to 1–3 and the traversal is a recursive CTE.
  - `outcomes(db, node) -> dict` returning `{runs, estimated, withheld, recent: [≤5 run nodes, newest first], failures: [note nodes of type failure about this node]}`. For an instrument the runs are those with `uses_instrument`; for a protocol or application, those with `ran`.
  - `queue(store, lab_id) -> dict` returning `{observed: [nodes of PROMOTABLE kinds with status observed, newest first], reuse: [{resource_id, target_project, requested_by, warnings} where reuse_state is still needs_decision]}`.
  - Every returned node is the `get_node` shape, so it is labeled.

- [ ] **Step 1: Write failing tests:**
  - `test_overview_counts_and_instrument_rollup`
  - `test_node_detail_depth_two_reaches_runs_through_protocol`
  - `test_outcomes_split_estimated_and_withheld`
  - `test_queue_lists_observed_and_pending_reuse`
  - `test_queue_drops_reuse_after_decision`
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): lab overview, node detail, outcomes and steward queue`.

### Task 8: HTTP API and CLI

**Files:**
- Modify: `src/labfactory/hosted.py` (routes plus a `memory` handler), `src/labfactory/cli.py`
- Test: `tests/test_memory_api.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Tasks 2, 6, 7 (and the `import_file` interface from Task 10, wired in that task).
- Routes (all use `_reviewer(request)` as the actor and the existing `domain_error` mapping; add `NotSteward` → 403):
  - `GET /api/memory/labs/{lab_id}`: `overview`
  - `GET /api/memory/labs/{lab_id}/queue`: `queue`
  - `POST /api/memory/labs/{lab_id}/{entry}`, with `entry` in `notes` `{text, note_type?, about?}`, `conventions` `{text}`, `maintenance` `{instrument_id, text, event?, occurred_at?}`, `calibrations` `{instrument_id, calibration}` and `stewards` `{person}`. Returns 201 with the node (or steward) dict.
  - `GET /api/memory/nodes/{id}?depth=N`: `node_detail`
  - `POST /api/memory/nodes/{id}/{action}`, with `action` in `promote` `{note?}`, `dismiss` `{reason}` and `retire` `{reason}`
  - `POST /api/memory/reuse` `{resource_id, project_id, decision, note}`: `decide_reuse`
- CLI group `labfactory memory`:
  - `overview LAB`, `node ID [--depth N]`, `queue LAB`
  - `note LAB --text T [--type correction|deviation|failure|general] [--about NODE ...] --by NAME`
  - `convention LAB --text T --by NAME`
  - `maintenance LAB INSTRUMENT --text T [--event maintenance|incident] [--at DATE] --by NAME`
  - `calibration LAB INSTRUMENT --file JSON --by NAME`
  - `promote ID --by NAME [--note T]`, `dismiss ID --by NAME --reason T`, `retire ID --by NAME --reason T`
  - `steward LAB PERSON --by NAME`
  - `reuse RESOURCE PROJECT {allow,deny} --by NAME --note T`
  - `backfill`, `demo`
  - Output is JSON on stdout. Errors go to stderr with exit code 1, matching the existing `wo` commands.
- `demo` calls `memory_reuse.seed_demo(store) -> dict`, which you add in this task. It:
  - creates lab `memory-demo-lab` (the `uvvis-lab.json` instruments under a new id and name "Memory demo lab")
  - registers two projects ("Vitamin B12 assay" and "Caffeine assay")
  - releases a procedure in the first (using `ARTIFACT_EXAMPLES["procedure"]`, as the tests do)
  - makes "Demo PI" a steward
  - records a lamp-replacement maintenance event, so the second project sees a warning
  - returns the ids. It is idempotent.

- [ ] **Step 1: Write failing tests** (use the `client` and `login` helpers from `tests/test_hosted_portal.py`, copied into a fixture):
  - `test_memory_api_note_promote_flow`: POST a steward (Ada), POST a note, GET the queue (it contains the note), POST promote, then GET the node (`verified: true`).
  - `test_memory_api_non_steward_gets_403`
  - `test_memory_api_rejects_unknown_entry_404`
  - `test_memory_api_reuse_decision`
  - `test_cli_memory_note_and_overview`
  - `test_cli_memory_demo_is_idempotent`
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): HTTP API, CLI and demo lab`.

### Task 9: MCP read tool

**Files:**
- Modify: `src/labfactory/mcp_server.py`, `src/labfactory/hosted_mcp.py`, `src/labfactory/cli.py` (the `serve` help text says "four agent tools"; update it)
- Test: `tests/test_mcp_stdio.py`, `tests/test_hosted_mcp.py` (update the tool-list assertions), plus a new `tests/test_memory_mcp.py`

**Interfaces:**
- Consumes: Task 7.
- Produces: tool `get_lab_memory(lab_id: str, node_id: str = "", kind: str = "") -> dict` on both servers. Docstring: `"Read what this lab has learned: instruments, calibrations, protocols, runs and notes. Items marked verified: false have not been checked by a lab steward."`
  - With no `node_id` it returns `overview`, plus `nodes` filtered by `kind` when `kind` is given (at most 50, newest first).
  - With a `node_id` it returns `node_detail(depth=1)`.
  - Read-only. On the hosted server, go through the existing `stored(...)` wrapper.

- [ ] **Step 1: Write failing tests:**
  - `test_get_lab_memory_overview_and_node` (local server, called directly through the FastMCP tool)
  - updated tool-list assertions in the existing MCP tests
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): expose lab memory to agents over MCP`.

### Task 10: Instrument file importers (allotropy, rainbow-api)

**Files:**
- Create: `src/labfactory/memory_import.py`, `tests/test_memory_import.py`, `tests/fixtures/memory/NOTICE.md`
- Create fixtures by copying:
  - `/tmp/claude-0/-home-user-scientific-software-factory/787a0970-53ef-5f45-980d-0702a709367b/scratchpad/src/allotropy/tests/parsers/thermo_fisher_visionlite/testdata/Thermo_VISIONlite_example_fixed.csv` → `tests/fixtures/memory/visionlite_fixed.csv` (MIT, Benchling-Open-Source/allotropy)
  - `/tmp/claude-0/-home-user-scientific-software-factory/787a0970-53ef-5f45-980d-0702a709367b/scratchpad/mini/brown.D/dad1B.ch` → `tests/fixtures/memory/brown.D/dad1B.ch` (LGPL-3.0, evanyeyeye/rainbow `tests/inputs/brown.D`)
  - If those paths are gone, re-fetch them from the upstream repositories named.
  - `NOTICE.md` credits both sources and their licenses.
- Modify:
  - `pyproject.toml`: add `[project.optional-dependencies] importers = ["allotropy>=0.1.150", "rainbow-api>=1.7,<2"]`, and add both to the `dev` group, so the tests run locally. Run `uv lock`.
  - `hosted.py`: wire `POST /api/memory/labs/{lab_id}/imports` with `{filename, content_base64, vendor?, instrument_id?}`.
  - `cli.py`: `memory import LAB FILE [--vendor V] [--instrument ID] --by NAME`. A directory path is zipped in memory first.
- Check `vercel.json`/`api/index.py`: confirm the hosted function installs only `[project] dependencies`, and note in the commit message how you confirmed it.

**Interfaces:**
- Produces: `import_file(store, lab_id, actor, filename: str, data: bytes, vendor: str | None = None, instrument_id: str | None = None) -> dict` (the run node). Behavior:
  - It rejects `len(data) > 4 * 1024 * 1024` with `ContextError`.
  - With `vendor` (an `allotropy.parser_factory.Vendor` name such as `THERMO_FISHER_VISIONLITE`), it calls `allotropy.to_allotrope.allotrope_from_io(io.BytesIO(data), filename, Vendor[vendor])`. `metadata` = `{manifest, measurements: n, measurement_times: sorted unique, device_type, detection_type, wavelengths_nm, units, samples: first 20, models: values of any "model number" / "equipment serial number" / "device identifier" keys}`.
  - With `filename` ending `.zip`, it extracts to a temporary directory. It rejects members with `..`, absolute paths or symlinks, more than 50 MB uncompressed, or not exactly one top-level `*.D` or `*.raw` directory. Then it calls `rainbow.read(dir)`. `metadata` = `{vendor, date, vialpos, signals: [{name, detector, method, instrument, unit, signal}]}`.
  - Anything else raises `ContextError("Choose an instrument export format.")`. An `ImportError` raises `LabMemoryError("Install labfactory[importers] to import instrument files.")`.
  - It stores the bytes in `memory_files` by sha256.
  - It creates a `run` node: `source_kind="import"`, `source_ref=sha256`, `body={format: "allotropy:<VENDOR>" | "rainbow", filename, file_digest, metadata, instrument_match: "given" | "model" | "unconfirmed"}`.
  - It adds a `uses_instrument` edge when `instrument_id` is given (it must exist), or when exactly one lab instrument's `model` equals one of the metadata models, ignoring case.

- [ ] **Step 1: Write failing tests** (module-level `pytest.importorskip("allotropy")` and `pytest.importorskip("rainbow")` in the relevant tests):
  - `test_import_visionlite_csv`: metadata has `wavelengths_nm == [500.0]`, 3 samples, and the node is observed.
  - `test_import_agilent_d_zip`: zip the fixture `brown.D`. `signals[0]` has `method == "DD-ALK6B.M"`, `instrument == "LC"` and `unit == "mAU"`.
  - `test_import_links_given_instrument`
  - `test_zip_rejects_unsafe_members`: one case each for traversal, an absolute path, oversize (a zip bomb of zeros), and two `.D` directories.
  - `test_import_without_readers_reports_install_hint`: monkeypatch `builtins.__import__` to fail for `allotropy`.
  - `test_import_api_roundtrip`: through `/api/memory/labs/{lab}/imports`.
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite (`uv sync --locked` first). Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): import instrument files with allotropy and rainbow`.

### Task 11: Steward panel in the reviewer portal

**Files:**
- Modify: `public/index.html`, `public/app.js` (follow the existing section, render and fetch patterns there)
- Test: `/home/user/scientific-software-factory/tests/integrated/memory.spec.mjs` (Playwright, run with `npx playwright test -c playwright.integrated.config.mjs tests/integrated/memory.spec.mjs --trace off` from the repo root; read `tests/integrated/procedures.spec.mjs` for the login and setup pattern)

**Interfaces:**
- Consumes: Task 8 routes.
- Produces a "Lab memory" section in the portal with:
  - a lab picker (from `GET /api/research-projects`, `labs`)
  - stewards, with an "Add steward" form
  - observed items with "Verify" and "Dismiss" (the latter asks for a reason)
  - pending reuse requests with their warnings and "Allow" / "Deny" (asks for a note)
  - verified items with "Retire"
  - Observed items show the text "Not verified by a lab steward". A 403 shows "Only a lab steward can do this."

- [ ] **Step 1: Write failing test** `memory panel verifies an observed note`: log in, seed via the API (steward plus note), open the panel, pick the lab, click Verify, and expect the note under verified items.
- [ ] **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the spec and the Python suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(memory): steward panel in the reviewer portal`.

### Task 12: Documentation

**Files:**
- Modify: `README.md` (in `lab-factory/`; add a "Lab memory" section), `docs/specs/2026-11-25-lab-factory-architecture-design.md` (one line under the architecture pointing at the new spec)
- Test: none. Verify that the commands in the README section run against a temporary database.

- [ ] **Step 1:** Write the README section: what lab memory is, observed vs verified, `labfactory memory demo`, the API routes, the MCP tool, and `uv sync --extra importers` for importers with the supported formats.
- [ ] **Step 2:** Run each README command against `--db /tmp/.../memdemo.db` and expect exit code 0.
- [ ] **Step 3:** Commit `docs(memory): document lab memory`.
