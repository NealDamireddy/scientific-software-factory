# Analysis-Type Registry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `analysis_app` work orders dispatch through an explicit, persisted analysis type resolved from a registry. Today they branch on hard-coded experiment IDs. Move the B12, honey and procedure demos out of the core package.

**Architecture:** A new `labfactory.analysis_types` package defines an `AnalysisType` base class and a lazy registry. Each work order stores its `analysis_type` in a new `work_orders` column, chosen at creation. Existing rows are backfilled once, using the legacy ID rules. Core modules (`workorders`, `agent`, `artifacts`, `checks`, `cli`, `hosted._details`) call the registry instead of importing `b12_service`, `honey_service` or `tabular_service`. Tabular stays in core as the general type. B12, honey, the procedure walkthrough and their HTTP routes move to `labfactory.demos`, which `hosted.py` imports as its composition root.

**Tech Stack:** Python 3.11+, SQLite (stdlib `sqlite3`), Starlette, pytest, uv.

**Spec:** The "Design" section below. It comes from the 2026-11-30 review of `lab-factory/`, which found that `analysis_app` defaults to B12 and branches on the IDs `honey-moisture-sim-v1` and `tabular-*` in `workorders.py:99-113`, `workorders.py:139`, `checks.py:133`, `artifacts.py:240`, `agent.py:71-108` and `hosted.py:145-170`.

## Design

- `analysis_type` is a property of a **work order**, not of an experiment. Adding a field to `Experiment` would change `canonical_digest` for every stored revision. The column is required when `kind == "analysis_app"` and forbidden otherwise.
- The registry maps a name to a module path and imports that module lazily on first `get()`. The module exposes `TYPE`. Importing the registry never imports a demo.
- Built-in names: `tabular` (core), `b12` (demo), `honey` (demo).
- Behaviour, check results, HTTP paths, MCP tool names and the frontend (`public/*.js`) do not change. The one visible change is that work-order JSON gains an `analysis_type` key.
- The legacy ID rules survive only in the one-time backfill SQL in `store.py`.

## Global Constraints

- Run every command from `lab-factory/`. The test suite is `uv run --locked pytest tests -v`, and it must pass at the end of every task.
- Execute on a new branch cut after the current uncommitted `lab-factory/` work is committed. A worktree created before that commit will not contain it.
- Do not change `Experiment`, `Lab` or `canonical_digest`. Stored revision digests must stay byte-identical.
- Do not change any URL under `/api/`, any MCP tool name or signature, or anything in `public/`.
- An existing hosted database must upgrade in place when `Store(path)` opens it. Upgrading an already-upgraded database must be a no-op.
- Error text for a missing type is exactly `Choose an analysis type: b12, honey, tabular` (names sorted, joined with `", "`).
- End each commit message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A pre-upgrade database holds B12, honey and tabular analysis orders.** Each row is backfilled to the right type, and a pending honey submission can still be approved. Tests: Task 4 (`test_backfill_assigns_legacy_types`) and Task 5 (`test_legacy_honey_order_approves_after_upgrade`).
2. **The same database is opened twice, or a tabular-prefixed ID is already typed differently.** The second open changes nothing, and the backfill never overwrites a non-NULL type. Test: Task 4 (`test_backfill_is_idempotent_and_preserves_existing_types`).
3. **`labfactory wo create --kind analysis_app` runs without `--analysis-type`.** The CLI exits 1 with the exact error, and no order row is written. Test: Task 6 (`test_cli_analysis_order_requires_type`).
4. **A user's own experiment ID starts with `tabular-` or equals `honey-moisture-sim-v1`, and it gets a procedure or run-plan order.** The agent receives the generic instructions and no analysis payload. Test: Task 6 (`test_lookalike_experiment_id_gets_generic_context`).
5. **The tabular Codex worker scans the queue while B12 and honey orders are open.** It claims only orders with `analysis_type == "tabular"`. Test: Task 6 (`test_worker_selects_only_tabular_orders`).

---

### Task 1: Analysis-type registry

**Files:**
- Create: `src/labfactory/analysis_types/__init__.py`
- Test: `tests/test_analysis_types.py`

**Interfaces:**
- Produces:
  - `class UnknownAnalysisType(LookupError)`
  - `class AnalysisType` with `name: str` and these overridable methods and defaults:
    - `prepare_order(self, store, lab, experiment, *, intake: bool) -> dict | None` returns `None`. A non-None value is stored as the order's reference brief.
    - `check(self, store, order, lab, experiment, artifact: dict, *, approval: int | None = None) -> tuple[list[CheckResult], dict | None]` raises `NotImplementedError`. The second item is an optional report.
    - `record_report(self, db, order_id: str, number: int, report: dict) -> None` does nothing.
    - `agent_context(self, store, order, lab, experiment, context: dict) -> dict` returns `context` unchanged.
    - `render(self, artifact: dict) -> str` returns `json.dumps(artifact, ensure_ascii=True, indent=2)`.
    - `reviewer_page(self, store, order, *, submission, before_event) -> dict` returns `{}`.
    - `submission_extras(self, store, order, number: int) -> dict` returns `{}`.
  - `BUILTIN: dict[str, str]` maps name to module path. It is empty in this task. Each module exposes `TYPE`.
  - `names() -> tuple[str, ...]` returns the sorted union of `BUILTIN` and the registered names.
  - `get(name: str | None) -> AnalysisType` raises `UnknownAnalysisType("Choose an analysis type: " + ", ".join(names()))` for `None` or an unknown name.
  - `register(atype: AnalysisType) -> None` raises `ValueError` when the name is already registered or built in.
- Constraint: the module must not import `workorders`, `store` or any service at import time. Put type hints under `TYPE_CHECKING`.

- [ ] **Step 1: Write the failing tests**

```python
import pytest
from labfactory import analysis_types as at


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    monkeypatch.setattr(at, "_registered", {})
    monkeypatch.setattr(at, "BUILTIN", {})


class Fake(at.AnalysisType):
    name = "fake"


def test_register_and_get_returns_same_instance():
    fake = Fake()
    at.register(fake)
    assert at.get("fake") is fake
    assert at.names() == ("fake",)


def test_register_rejects_duplicate_name():
    at.register(Fake())
    with pytest.raises(ValueError):
        at.register(Fake())


@pytest.mark.parametrize("name", [None, "nope"])
def test_unknown_type_lists_choices(name):
    at.register(Fake())
    with pytest.raises(at.UnknownAnalysisType, match="^Choose an analysis type: fake$"):
        at.get(name)


def test_default_render_is_exact_json():
    assert Fake().render({"b": 1, "a": "é"}) == '{\n  "b": 1,\n  "a": "\\u00e9"\n}'
```

- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --locked pytest tests/test_analysis_types.py -v`. Expected: an error with `ModuleNotFoundError: No module named 'labfactory.analysis_types'`.
- [ ] **Step 3: Implement the module above.** `get` checks `_registered` first. Otherwise it calls `importlib.import_module(BUILTIN[name]).TYPE`, caches the result in `_registered` and returns it.
- [ ] **Step 4: Run them and confirm they pass.** Same command. Expected: 5 passed.
- [ ] **Step 5: Commit** with `refactor(lab-factory): add analysis-type registry`.

---

### Task 2: Tabular analysis type (core)

**Files:**
- Create: `src/labfactory/analysis_types/tabular.py`
- Modify: `src/labfactory/analysis_types/__init__.py` (add `"tabular": "labfactory.analysis_types.tabular"` to `BUILTIN`)
- Test: `tests/test_analysis_types.py`

**Interfaces:**
- Consumes: `AnalysisType` from Task 1. From `tabular_service` it uses `submission_checks(store, order, artifact, *, approval=None)`, `record_report(db, order_id, number, report)`, `public_context(store, order)`, `reviewer_context(store, order)` and `list_runs(db, order_id)`. It also uses `tabular_analysis.author_instructions(languages)`.
- Produces: `TYPE = TabularAnalysis()` with `name = "tabular"` and these overrides:
  - `prepare_order(..., intake)` raises `WorkOrderError("Create this analysis from a protocol and readings upload.")` when `intake` is false. Otherwise it returns `None`.
  - `check` returns `tabular_service.submission_checks(store, order, artifact, approval=approval)`.
  - `record_report` delegates to `tabular_service.record_report`.
  - `agent_context` holds the body of `agent.py:81-104`, moved verbatim: the `analysis` payload, the empty artifact example, the language, the instructions and research-context suffix, and the redacted rejection reason.
  - `reviewer_page` returns `{"analysis": ..., "runs": ...}` when `before_event is None`, as at `hosted.py:145-147`. Otherwise it returns `{}`.
  - `submission_extras` returns `{"control": <json.loads(report) or None>}` from the `tabular_reports` row for `(order.id, number)`.

- [ ] **Step 1: Write the failing tests.** Import `request_data`, `_artifact` and `_create` from `tests/test_tabular_service.py`. Add `__init__.py` to `tests/` if the import needs it, or copy the fixture into `conftest.py`.

```python
def test_tabular_type_matches_service_checks(store, request_data):
    order_id = _create(store, request_data)
    orders = WorkOrders(store)
    order = orders.get(order_id)
    lab, exp = orders.pinned_context(order_id)
    tabular = at.get("tabular")
    assert tabular.check(store, order, lab, exp, _artifact()) == \
        tabular_service.submission_checks(store, order, _artifact())


def test_tabular_type_requires_intake(store):
    with pytest.raises(WorkOrderError, match="protocol and readings upload"):
        at.get("tabular").prepare_order(store, None, None, intake=False)
```

The `isolated_registry` fixture from Task 1 must apply only to the Task 1 tests. Move it into those tests or into a class.

- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --locked pytest tests/test_analysis_types.py -v`. Expected: `UnknownAnalysisType`.
- [ ] **Step 3: Implement `analysis_types/tabular.py` and the `BUILTIN` entry.**
- [ ] **Step 4: Run them and confirm they pass,** then run the full suite: `uv run --locked pytest tests -v`. Expected: all pass. Production callers are unchanged so far.
- [ ] **Step 5: Commit** with `refactor(lab-factory): register tabular analysis type`.

---

### Task 3: B12 and honey analysis types (demo)

**Files:**
- Create: `src/labfactory/analysis_types/b12.py` and `src/labfactory/analysis_types/honey.py`. Task 7 moves both into `labfactory/demos/`.
- Modify: `src/labfactory/analysis_types/__init__.py` (add `b12` and `honey` to `BUILTIN`)
- Test: `tests/test_analysis_types.py`

**Interfaces:**
- Consumes: `b12_service.require_calibration`, `b12_service.calibration_checks`, `b12_analysis.check_source`, and `agent.B12_INSTRUCTIONS` (copy the string into `b12.py` and let Task 6 delete it from `agent.py`). From the honey side: `honey_service.current_snapshot`, `require_context` and `INSTRUCTIONS`, `honey_analysis.check`, and `honey_service.list_runs`.
- Produces:
  - `b12.TYPE` (`name = "b12"`):
    - `prepare_order` calls `require_calibration(lab, experiment)` and returns `None`.
    - `check` returns `([*calibration_checks(lab, exp), *check_source(parse_source(artifact))], None)`.
    - `agent_context` sets `instructions` to the B12 text and `artifact_example` to `{"source": "def analyze(readings, slope, intercept):\n    # Implement the pinned calibration.\n    pass\n"}`.
    - `render` returns `parse_source(artifact)`.
  - `b12.parse_source(data: dict) -> str` raises `ArtifactError`. In this task it returns `parse_artifact("analysis_app", data).source`. Task 6 moves the body here.
  - `honey.TYPE` (`name = "honey"`):
    - `prepare_order` takes `snapshot = current_snapshot()`, calls `require_context(lab, experiment, snapshot)` and returns `snapshot`.
    - `check` calls `require_context(lab, exp, store.reference_brief(order.id))` and returns `(honey_analysis.check(artifact), None)`.
    - `agent_context` calls `require_context` with the brief, then sets `instructions` to `honey_service.INSTRUCTIONS` and `artifact_example` to `{"algorithm": [], "table": [], "citations": [], "tests": []}`.
    - `reviewer_page` returns `{"runs": list_runs(...)}` only when `before_event is None and submission in (None, "latest")`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_b12_type_passes_bundled_example_and_fails_wrong_source(store):
    order_id = b12_service.create_order(store, "Reviewer")["id"]
    order, (lab, exp) = WorkOrders(store).get(order_id), WorkOrders(store).pinned_context(order_id)
    good = (SRC / "b12_example.py").read_text(encoding="utf-8")
    results, report = at.get("b12").check(store, order, lab, exp, {"source": good})
    assert all_passed(results) and report is None
    bad = "def analyze(readings, slope, intercept):\n    return 0\n"
    assert not all_passed(at.get("b12").check(store, order, lab, exp, {"source": bad})[0])


def test_honey_type_passes_example_submission(store):
    order_id = honey_service.create_order(store, "Reviewer")["id"]
    order, (lab, exp) = WorkOrders(store).get(order_id), WorkOrders(store).pinned_context(order_id)
    artifact = json.loads((EXAMPLES / "honey-analysis.json").read_text())
    assert all_passed(at.get("honey").check(store, order, lab, exp, artifact)[0])
```

`SRC` is `Path(labfactory.__file__).parent`. `EXAMPLES` comes from `conftest.py`.

- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --locked pytest tests/test_analysis_types.py -v`. Expected: `UnknownAnalysisType` for `b12` and `honey`.
- [ ] **Step 3: Implement both modules and their `BUILTIN` entries.**
- [ ] **Step 4: Run the full suite.** Run `uv run --locked pytest tests -v`. Expected: all pass.
- [ ] **Step 5: Commit** with `refactor(lab-factory): register b12 and honey analysis types`.

---

### Task 4: Persist `analysis_type` on work orders

**Files:**
- Modify: `src/labfactory/store.py`. That means the `work_orders` entry of `_SCHEMA` and `_initialize_schema` (about lines 205-245).
- Modify: `src/labfactory/workorders.py` (the `WorkOrder` dataclass)
- Test: `tests/test_store.py`

**Interfaces:**
- Produces:
  - A `work_orders.analysis_type TEXT` column (nullable) in the CREATE statement, placed after `kind`.
  - `WorkOrder.analysis_type: str | None = None` as the last field.
  - `Store._initialize_schema` adds the column when `PRAGMA table_info(work_orders)` lacks it. The early return must also require the column to be present.
  - In the same transaction, after any legacy rebuild and after `ALTER TABLE work_orders ADD COLUMN analysis_type TEXT`, it runs exactly:

```sql
UPDATE work_orders SET analysis_type = CASE
  WHEN substr(experiment_id, 1, 8) = 'tabular-' THEN 'tabular'
  WHEN experiment_id = 'honey-moisture-sim-v1' THEN 'honey'
  ELSE 'b12' END
WHERE kind = 'analysis_app' AND analysis_type IS NULL
```

- [ ] **Step 1: Write the failing tests.** Build the pre-upgrade database with raw `sqlite3`: the current `work_orders` DDL without the new column, plus the other `_SCHEMA` tables. Follow `tests/test_b12_service.py::test_legacy_database_upgrade_preserves_ids_and_release_history`.

```python
def test_backfill_assigns_legacy_types(tmp_path):
    path = _legacy_db(tmp_path, [
        ("WO-1", "b12-analysis-sim-v1", "analysis_app"),
        ("WO-2", "honey-moisture-sim-v1", "analysis_app"),
        ("WO-3", "tabular-abc", "analysis_app"),
        ("WO-4", "tabular-abc", "procedure"),
    ])
    with Store(path) as store:
        rows = dict(store.connection.execute("SELECT id, analysis_type FROM work_orders"))
    assert rows == {"WO-1": "b12", "WO-2": "honey", "WO-3": "tabular", "WO-4": None}


def test_backfill_is_idempotent_and_preserves_existing_types(tmp_path):
    path = _legacy_db(tmp_path, [("WO-1", "tabular-x", "analysis_app")])
    Store(path).close()
    sqlite3.connect(path).execute("UPDATE work_orders SET analysis_type='b12'").connection.commit()
    with Store(path) as store:
        assert store.connection.execute("SELECT analysis_type FROM work_orders").fetchone()[0] == "b12"
```

- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --locked pytest tests/test_store.py -v`. Expected: `no such column: analysis_type`.
- [ ] **Step 3: Implement the schema change and the backfill.**
- [ ] **Step 4: Run the full suite.** Run `uv run --locked pytest tests -v`. Expected: all pass. Some tests compare exact `asdict(order)` or order JSON. Add `"analysis_type"` to their expected keys, and to nothing else.
- [ ] **Step 5: Commit** with `feat(lab-factory): persist analysis type on work orders`.

---

### Task 5: Dispatch work-order lifecycle through the registry

**Files:**
- Modify: `src/labfactory/workorders.py`. That covers `create` (lines 83-128), `_check` (lines 135-158), `submit` (lines 185-206) and `approve` (lines 252-262).
- Modify: `src/labfactory/tabular_service.py` (`is_order`; the `create` call at line 244)
- Modify: `src/labfactory/honey_service.py` (`is_honey_order`, `catalog`, `create_order`)
- Modify: `src/labfactory/b12_service.py` (`_order`, `catalog`, `create_order`)
- Test: `tests/test_workorders.py`

**Interfaces:**
- Consumes: Tasks 1-4.
- Produces:
  - `WorkOrders.create(self, experiment_id, kind, objective, *, actor="operator", analysis_type: str | None = None, intake: bool = False) -> WorkOrder`. `tabular_upload` is removed; callers pass `intake=True`.
  - In `create`, when `kind == "analysis_app"`, it calls `analysis_types.get(analysis_type)`, re-raising `UnknownAnalysisType` as `WorkOrderError` with the same text. Then `snapshot = atype.prepare_order(self.store, lab, exp, intake=intake)`, and `analysis_type` is written in the INSERT.
  - When `kind != "analysis_app"` and `analysis_type is not None`, `create` raises `WorkOrderError("Only analysis_app orders take an analysis type.")`.
  - `WorkOrders._check(order, data) -> tuple[list[CheckResult], dict | None]`. For `analysis_app` it returns `analysis_types.get(order.analysis_type).check(...)`. The procedure and run-plan paths are unchanged and return `(results, None)`.
  - `submit` and `approve` use `_check` for every kind. `submit` calls `atype.record_report(...)` when the report is not `None`. In `approve`, `approval=submission` is passed through.
  - The service predicates become `order.kind == "analysis_app" and order.analysis_type == "<name>"`. The `catalog` SQL in the honey and B12 services filters on `analysis_type = ?`.
  - Each service's `create_order` passes `analysis_type="tabular" | "honey" | "b12"`.
- `workorders.py` must no longer contain the strings `honey_service`, `tabular_service` or `b12_service`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_analysis_order_requires_type(orders, store):
    with pytest.raises(WorkOrderError, match="^Choose an analysis type: b12, honey, tabular$"):
        orders.create("b12-vial-a", "analysis_app", "x")
    assert orders.list() == []


def test_non_analysis_order_rejects_type(orders):
    with pytest.raises(WorkOrderError, match="Only analysis_app"):
        orders.create("b12-vial-a", "run_plan", "x", analysis_type="b12")


def test_legacy_honey_order_approves_after_upgrade(tmp_path):
    path = tmp_path / "lf.db"
    with Store(path) as store:
        order_id = honey_service.create_order(store, "Reviewer")["id"]
        orders = WorkOrders(store)
        orders.claim(order_id, "w")
        assert orders.submit(order_id, "w", json.loads((EXAMPLES / "honey-analysis.json").read_text())).passed
    raw = sqlite3.connect(path)
    raw.execute("UPDATE work_orders SET analysis_type=NULL")
    raw.commit(); raw.close()
    with Store(path) as store:
        assert WorkOrders(store).get(order_id).analysis_type == "honey"
        assert WorkOrders(store).approve(order_id, "Reviewer", 1).status == "released"


def test_workorders_has_no_service_imports():
    text = (SRC / "workorders.py").read_text()
    assert not any(s in text for s in ("honey_service", "tabular_service", "b12_service"))
```

For the legacy honey test, run `UPDATE work_orders SET analysis_type=NULL` through raw `sqlite3`, then reopen `Store(path)`.

- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --locked pytest tests/test_workorders.py -v`.
- [ ] **Step 3: Implement the changes listed under Interfaces.**
- [ ] **Step 4: Run the full suite.** Run `uv run --locked pytest tests -v`. Expected: all pass. Existing `test_b12_service`, `test_honey_service` and `test_tabular_*` tests must pass unchanged, apart from the `tabular_upload` to `intake` rename.
- [ ] **Step 5: Commit** with `refactor(lab-factory): dispatch analysis orders by stored type`.

---

### Task 6: Dispatch the edges (agent, artifacts, checks, CLI, portal, worker)

**Files:**
- Modify: `src/labfactory/agent.py` (lines 24-33 and 69-108)
- Modify: `src/labfactory/artifacts.py`. That covers `AnalysisApp`, `parse_artifact` (lines 162-173), `render_artifact` (lines 237-252), the `ARTIFACT_EXAMPLES["analysis_app"]` entry, and the `MAX_SOURCE_CHARS` import. Rename `_fields` to `require_fields`.
- Modify: `src/labfactory/analysis_types/b12.py` (`parse_source` gets the real body)
- Modify: `src/labfactory/checks.py` (remove the `AnalysisApp` branch at lines 133-137)
- Modify: `src/labfactory/cli.py` (`--analysis-type` on `wo create`; `render_artifact` call at line 85)
- Modify: `src/labfactory/hosted.py` (`_details`, lines 135-174)
- Modify: `src/labfactory/tabular_worker.py` (line 147)
- Test: `tests/test_agent.py`, `tests/test_artifacts.py`, `tests/test_checks.py`, `tests/test_cli.py`, `tests/test_tabular_worker.py`

**Interfaces:**
- Consumes: the `AnalysisType` methods from Task 1 and `b12.parse_source` from Task 3.
- Produces:
  - `KINDS` is unchanged. `parse_artifact("analysis_app", ...)` raises `ArtifactError("analysis artifacts are parsed by their analysis type")`. `AnalysisApp` is deleted. The source-length and printable checks move into `b12.parse_source`, along with `MAX_SOURCE_CHARS`.
  - `render_artifact(kind: str, data: dict, *, analysis_type: str | None = None) -> str`. For `analysis_app` it returns `analysis_types.get(analysis_type).render(data)`. Callers pass `order.analysis_type`.
  - `ARTIFACT_EXAMPLES` keeps only `run_plan` and `procedure`.
  - `check_artifact(artifact: RunPlan | Procedure, lab, experiment)`.
  - `AgentTools.get_work_order_context` builds the base context with `ARTIFACT_EXAMPLES.get(order.kind, {})` and `INSTRUCTIONS`. Then, for `analysis_app`, it replaces the context with `analysis_types.get(order.analysis_type).agent_context(...)`. The reference-brief branch (`elif brief is not None`) applies only when `order.kind != "analysis_app"`. `B12_INSTRUCTIONS` is deleted.
  - `hosted._details` merges `atype.reviewer_page(...)` into `page` and `atype.submission_extras(...)` into each submission value, for `analysis_app` only. It no longer imports `honey_service`.
  - CLI: `wo create --analysis-type {names()}`, optional and passed through.
  - `tabular_worker` eligibility is `item["kind"] == "analysis_app" and item.get("analysis_type") == "tabular"`.

- [ ] **Step 1: Write the failing tests.**

```python
# test_cli.py
def test_cli_analysis_order_requires_type(tmp_path, capsys, ...):
    assert main(["--db", db, "wo", "create", "b12-vial-a", "--kind", "analysis_app", "--objective", "x"]) == 1
    assert "Choose an analysis type: b12, honey, tabular" in capsys.readouterr().err
    with Store(db) as s:
        assert s.connection.execute("SELECT COUNT(*) FROM work_orders").fetchone()[0] == 0

# test_agent.py
@pytest.mark.parametrize("exp_id", ["tabular-mine", "honey-moisture-sim-v1"])
def test_lookalike_experiment_id_gets_generic_context(store, uvvis_lab_dict, b12_experiment_dict, exp_id):
    b12_experiment_dict["id"] = exp_id
    ...  # put lab and experiment, create a procedure order
    context = AgentTools(store).get_work_order_context(order_id)
    assert context["instructions"].startswith("Build the artifact from the pinned lab")
    assert "analysis" not in context

def test_b12_agent_context_unchanged(store):
    order_id = b12_service.create_order(store, "R")["id"]
    context = AgentTools(store).get_work_order_context(order_id)
    assert context["instructions"].startswith("Write Python source for the single function analyze(")
    assert context["work_order"]["analysis_type"] == "b12"

# test_tabular_worker.py
def test_worker_selects_only_tabular_orders(...):
    # Queue a b12 order, a honey order and a tabular order. The worker's
    # selection loop must call process() for the tabular order only.
```

For the worker test, use the fake-session pattern that already exists in `tests/test_tabular_worker.py`. Stub `_call` to return the three listing dicts and record the IDs passed to `process`.

Update `test_artifacts.py:20-21` to assert `set(ARTIFACT_EXAMPLES) == {"procedure", "run_plan"}` and that `parse_artifact("analysis_app", {"source": "x"})` raises `ArtifactError`. Delete the `AnalysisApp` assertion in `test_checks.py:40-41`. A B12 equivalent already exists in Task 3.

- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --locked pytest tests/test_cli.py tests/test_agent.py tests/test_tabular_worker.py tests/test_artifacts.py -v`.
- [ ] **Step 3: Implement the changes listed under Interfaces.**
- [ ] **Step 4: Run the full suite, then a grep.** Run `uv run --locked pytest tests -v`, then `grep -nE "honey_service|b12_service|EXPERIMENT_ID|startswith\(\"tabular-" src/labfactory/{agent,artifacts,checks,cli,workorders}.py`. Expected: all tests pass and the grep prints nothing.
- [ ] **Step 5: Commit** with `refactor(lab-factory): resolve analysis behaviour from the registry at every edge`.

---

### Task 7: Move the demos into `labfactory.demos`

**Files:**
- Create: `src/labfactory/demos/__init__.py` (docstring: "Bundled simulated demos. Core modules must not import this package.")
- Move with `git mv`: `b12_analysis.py`, `b12_service.py`, `b12_example.py`, `honey_analysis.py`, `honey_service.py` and `procedure_demo.py` go to `src/labfactory/demos/`. `analysis_types/b12.py` and `analysis_types/honey.py` become `demos/b12_type.py` and `demos/honey_type.py`.
- Create: `src/labfactory/demos/routes.py`
- Modify: `src/labfactory/analysis_types/__init__.py` (`BUILTIN` paths become `labfactory.demos.b12_type` and `labfactory.demos.honey_type`)
- Modify: `src/labfactory/hosted.py`. Remove `example`, `b12_*` and `honey_*` handlers and their routes (lines 233-251, 254-256, 329-366 and 435-490). Mount `*demo_routes.routes()`.
- Modify: `src/labfactory/procedure_drafts.py:174` and `src/labfactory/cli.py:110` (import path `from .demos import procedure_demo`)
- Modify: every test that imports a moved module (`sed -i '' 's/labfactory\.\(b12_analysis\|b12_service\|honey_analysis\|honey_service\|procedure_demo\)/labfactory.demos.\1/g' tests/*.py`) and `SRC / "b12_example.py"` paths.
- Modify: `vercel.json` `includeFiles` only if the moved files fall outside `src/labfactory/**`. They do not, so verify and leave it unchanged.
- Modify: `README.md`. Add a short "Core and demos" paragraph under "Release and review" that states the boundary and the `analysis_type` field.
- Test: `tests/test_architecture.py`

**Interfaces:**
- Produces: `demos.routes.routes() -> list[starlette.routing.Route]`. It returns the same paths, methods and handlers that were removed from `hosted.py`, moved verbatim. Handlers reach the shared helpers (`_reviewer`, `_json_body`, `_response`, `run_store`, `run_in_threadpool`, `PROJECT`) through `from .. import hosted` used as `hosted._reviewer(...)` at call time.
- In `hosted.py`, put `from .demos import routes as demo_routes` immediately before `portal = Starlette(`, with the comment `# Composition root: demos mount here; core modules never import them.`

- [ ] **Step 1: Write the failing architecture test.**

```python
import subprocess, sys

CORE = ["labfactory.workorders", "labfactory.agent", "labfactory.artifacts", "labfactory.checks",
        "labfactory.cli", "labfactory.store", "labfactory.analysis_types", "labfactory.tabular_service",
        "labfactory.mcp_server"]

def test_core_imports_no_demo_module():
    code = ("import sys, importlib\n"
            f"for m in {CORE!r}: importlib.import_module(m)\n"
            "bad = sorted(m for m in sys.modules if m.startswith('labfactory.demos') "
            "or m.split('.')[-1] in ('b12_service','honey_service','b12_analysis','honey_analysis'))\n"
            "assert not bad, bad")
    subprocess.run([sys.executable, "-I", "-c", code], check=True)


def test_demo_modules_live_in_demos_package():
    import importlib.util
    from labfactory import analysis_types
    for name in ("b12_service", "honey_service", "b12_analysis", "honey_analysis", "procedure_demo"):
        assert importlib.util.find_spec(f"labfactory.{name}") is None
        assert importlib.util.find_spec(f"labfactory.demos.{name}") is not None
    assert analysis_types.BUILTIN["b12"].startswith("labfactory.demos.")
    assert analysis_types.BUILTIN["honey"].startswith("labfactory.demos.")


def test_demo_routes_still_mounted():
    from labfactory.hosted import portal
    paths = {r.path for r in portal.routes}
    assert {"/api/example", "/api/b12", "/api/honey", "/api/honey/orders/{id}/run"} <= paths
```

- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --locked pytest tests/test_architecture.py -v`. Expected: `test_demo_modules_live_in_demos_package` fails because `labfactory.b12_service` is still found. `test_core_imports_no_demo_module` should already pass after Task 6, and it stays as a regression guard. If it fails, a core import was missed in Task 6: fix that first.
- [ ] **Step 3: Do the moves.** Fix the relative imports in the moved files (`from .checks` becomes `from ..checks`), create `demos/routes.py` and update `hosted.py`.
- [ ] **Step 4: Run the full suite, then smoke-test the portal.** Run `uv run --locked pytest tests -v`. Then run `uv run --locked python scripts/serve_portal.py` and, in a browser, open the B12, Honey moisture, Procedures walkthrough and Analysis tabs. Expected: all tests pass, and each tab loads and creates an order exactly as before.
- [ ] **Step 5: Commit** with `refactor(lab-factory): move simulated demos out of the core package`.

---

## Known residue (out of scope, follow-up candidates)

- `procedure_drafts` still has a `demo` column and lazily imports `demos.procedure_demo` for the teaching method. Removing it means giving procedure drafts their own extension hook.
- The tabular contract stays `analyze(standards, signal, factor)`. Supporting non-calibration analyses means adding a new registered type, which this plan makes possible but does not do.
- Drift plots keep their own `drift_requests` queue rather than work orders.
