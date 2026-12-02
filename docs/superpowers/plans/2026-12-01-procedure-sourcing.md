# Procedure Sourcing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a researcher's question has no attached method text, a connected worker finds open-access sources (databases, then the web), the server downloads and attaches them, and the existing drafter writes a cited procedure; if nothing is found, it writes an unsourced draft that a reviewer must sign off step by step.

**Architecture:** Sourcing becomes a `stage` of the existing `procedure_author_jobs` lease. The worker's model only writes queries and picks candidates; the server runs connectors, downloads text through a guarded fetcher, stores it as lab library text, pins it, and decides the tier. Unsourced drafts carry `unsourced: true` steps that only the server-recorded tier 4 allows, and approval requires one sign-off per step.

**Tech Stack:** Python 3.14, Starlette, SQLite (`labfactory.store`), FastMCP, httpx, pypdf (new), Codex CLI via `lab_codex_worker.run_worker`; React/Next in `reference-ui/`; vanilla JS reviewer portal in `lab-factory/public/app.js`.

**Spec:** `docs/procedure-sourcing-design.html` (approved 2026-12-01). Read it before starting any task.

All paths below are relative to the repository root. Python tests run from `lab-factory/` with `uv run --locked pytest <path> -v`. UI tests run from the root with `node --test <file>`.

## Global Constraints

- v1 is local-only: sourcing runs only when `LABFACTORY_LOCAL_DB` is set. Elsewhere, and whenever `LABFACTORY_SOURCING=0`, intake keeps today's immediate question, and the sourcing MCP tools return `{"error": "Source finding is available in local workspaces."}`.
- Web sources (tier 3) are on unless `LABFACTORY_WEB_SOURCES=0`, which the **server** enforces.
- The model never supplies source text. Only server code downloads, extracts and stores it.
- Only the server sets `source_tier`. Unsourced steps are valid only on an order whose `source_tier` is 4, submitted through `submit_procedure_draft`.
- A draft is entirely sourced or entirely unsourced (no mixing).
- Limits: at most 3 picks per `submit_procedure_sources` call; 10 s timeout per fetch; at most 3 redirects; 5 MB raw body; 256 KB of extracted text (`library.MAX_TEXT_BYTES`); 8 pins and 512 KB pinned per order (`MAX_PINNED`, `MAX_PINNED_BYTES`).
- Allowed fetch content types: `text/html`, `application/pdf`, `application/xml`, `text/xml`, `application/json`, `text/plain`. HTTPS only. Refuse private, loopback, link-local, multicast, reserved and unspecified addresses, re-checked on every redirect.
- Stored kinds: Europe PMC → `paper`; protocols.io → `note`; web → `paper` if PDF, else `note`.
- Fetched library entries: lab scope, `source_id = "fetched-" + sha256(url).hexdigest()[:16]`, `origin = url`.
- Copy (exact): status `finding_sources` → "Looking for published methods…"; with no worker → "Waiting for a worker to look for sources."; unsourced card heading → "Unsourced draft — needs sign-off"; checkbox → "I've checked this step".

## Review Focus

1. **The lease expires while sourcing runs** (slow model or fetch). Expect `submit_procedure_sources` to refuse, attach nothing, and leave `stage`/`source_tier` unchanged. Pinned by `test_submit_after_lease_expiry_attaches_nothing` in Task 5.
2. **A picked candidate has no open full text or its download fails.** Expect it to be skipped and counted as not attached. If none attach at tier 2, tier 3 runs next, not tier 4. Pinned by `test_failed_download_is_skipped_not_fatal` in Task 5.
3. **The same source is found by two queries or was already pinned.** Expect one library entry and one pin. Pinned by `test_duplicate_picks_attach_once` in Task 5.
4. **Extracted text exceeds 256 KB.** Expect truncation at the last line break under the limit, not an error. Pinned by `test_extract_truncates_at_line_boundary` in Task 3.
5. **No worker is connected when the question is asked.** Expect the card to say it is waiting and offer to supply the method; a source supplied there goes straight to authoring. Pinned by `test_attach_source_while_finding_sources` in Task 9 and the `draftStatus` test in Task 10.

---

### Task 1: Schema for stages, candidates, provenance and sign-offs

**Files:**
- Modify: `lab-factory/src/labfactory/store.py` (`_SCHEMA` around :127–:187, `_initialize_schema` :350)
- Test: `lab-factory/tests/test_store_sourcing_schema.py`

**Interfaces:**
- Produces columns `procedure_author_jobs.stage TEXT NOT NULL DEFAULT 'authoring'` and `procedure_author_jobs.source_tier INTEGER`.
- Produces tables:
  - `procedure_source_candidates(work_order_id, token, tier, candidate_id, connector, url, title, snippet, licence, PRIMARY KEY (work_order_id, token, candidate_id))`
  - `procedure_source_attempts(work_order_id, token, tier, attached INTEGER, PRIMARY KEY (work_order_id, token, tier))`: records that a tier was tried under a lease.
  - `library_provenance(entry_id INTEGER PRIMARY KEY REFERENCES library_entries(id), connector, licence, retrieved_at)`
  - `step_signoffs(work_order_id, submission, artifact_digest, step, reviewer, note, created_at DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (work_order_id, submission, step))`
  - `memory_release_provenance(resource_id, submission, provenance CHECK (provenance IN ('sourced','reviewer_signed')), PRIMARY KEY (resource_id, submission))`
- Produces `Store._add_missing_columns()`: runs on every open, *before* the early `return` in `_initialize_schema`.

- [ ] **Step 1: Write the failing tests**

```python
def test_new_store_has_sourcing_columns(tmp_path):
    store = Store(tmp_path / "s.sqlite3")
    cols = {r["name"] for r in store.connection.execute("PRAGMA table_info(procedure_author_jobs)")}
    assert {"stage", "source_tier"} <= cols

def test_old_database_gains_columns_on_open(tmp_path):
    path = tmp_path / "old.sqlite3"
    Store(path).close()
    raw = sqlite3.connect(path)
    raw.executescript("""
      CREATE TABLE j2 AS SELECT work_order_id, token, expires FROM procedure_author_jobs;
      DROP TABLE procedure_author_jobs; ALTER TABLE j2 RENAME TO procedure_author_jobs;""")
    raw.close()
    store = Store(path)
    cols = {r["name"] for r in store.connection.execute("PRAGMA table_info(procedure_author_jobs)")}
    assert {"stage", "source_tier"} <= cols

def test_sourcing_tables_exist(tmp_path):
    names = {r["name"] for r in Store(tmp_path / "s.sqlite3").connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"procedure_source_candidates", "procedure_source_attempts", "library_provenance",
            "step_signoffs", "memory_release_provenance"} <= names
```

- [ ] **Step 2: Run** `uv run --locked pytest tests/test_store_sourcing_schema.py -v`. Expected: 3 FAIL.
- [ ] **Step 3: Implement.** Add the tables to `_SCHEMA` and the two columns to the `procedure_author_jobs` statement. Add `_add_missing_columns()`: `PRAGMA table_info`, then `ALTER TABLE procedure_author_jobs ADD COLUMN …` for each missing column. Call it before the early return.
- [ ] **Step 4: Run** the new tests plus `tests/test_draft_jobs.py tests/test_queued_drafting.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(store): add sourcing stage, candidates, provenance and sign-off tables`

---

### Task 2: Library: fetched entries, byte-limited pins, reuse at intake

**Files:**
- Modify: `lab-factory/src/labfactory/library.py` (`pin` :186), `lab-factory/src/labfactory/investigations.py` (`_library_entries` :251)
- Test: `lab-factory/tests/test_library_fetched.py`

**Interfaces:**
- Produces `library.fetched_source_id(url: str) -> str`, which returns `"fetched-" + sha256(url)[:16]`.
- Produces `library.add_fetched(store, actor: str, *, lab_id: str, kind: str, title: str, origin: str, connector: str, licence: str | None, retrieved_at: str, text: str) -> dict`. It returns the `_entry` dict, writes `library_provenance`, and opens no transaction of its own (`_store` does).
- Changes `library.pin(store, work_order_id, entries) -> list[dict]` so it returns the **skipped** entries. It now stops at `MAX_PINNED_BYTES` as well as `MAX_PINNED`. Existing callers ignore the return value.
- `_library_entries` also ranks visible `fetched-` entries by title-term overlap (count ≥ 2), as it already does for `contributed-`.

- [ ] **Step 1: Write the failing tests**
  - `test_add_fetched_sets_origin_kind_and_provenance`: entry `origin == url`, `kind == "paper"`, `source_id == fetched_source_id(url)`, scope `lab:<id>`, and a `library_provenance` row with `connector == "europepmc"`.
  - `test_add_fetched_same_text_twice_is_one_revision`: revision stays 1.
  - `test_pin_stops_at_byte_limit`: three entries of 200 KB each; the first two pin and the third comes back in the returned skipped list.
  - `test_fetched_entry_is_offered_at_intake`: a lab has a fetched entry titled "Caffeine determination in soft drinks by UV spectrophotometry". `investigations._library_entries(store, lab_id, None, "Measure caffeine in soft drinks by UV")` includes its `document_id`.
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_library_fetched.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces. `add_fetched` validates with `_validate_text`, then calls `_store(store, actor, text, source_id, lab_scope(lab_id), kind, title, origin)`, then inserts or replaces the provenance row.
- [ ] **Step 4: Run** the new tests plus `tests/test_library.py tests/test_library_pins.py tests/test_investigations.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(library): store fetched sources with provenance and enforce pin bytes`

---

### Task 3: Guarded fetcher and text extraction

**Files:**
- Create: `lab-factory/src/labfactory/method_sources/__init__.py` (empty for now), `lab-factory/src/labfactory/method_sources/fetch.py`
- Modify: `lab-factory/pyproject.toml`: add `pypdf>=5,<7`, then run `uv lock`.
- Test: `lab-factory/tests/test_method_fetch.py`

**Interfaces:**
- Produces `class FetchRefused(Exception)`.
- Produces `@dataclass(frozen=True) class Fetched: url: str; content_type: str; body: bytes`.
- Produces `check_url(url: str, resolve=socket.getaddrinfo) -> None`. It raises `FetchRefused` for a non-https URL or for any resolved address where `ipaddress.ip_address(a).is_global` is false.
- Produces `fetch_url(client: httpx.Client, url: str, *, resolve=socket.getaddrinfo) -> Fetched`. It follows up to 3 redirects manually, with `follow_redirects=False` and `check_url` on each hop. It streams the body and aborts above 5 MB, and refuses disallowed content types. It sends no cookies.
- Produces `extract_text(content_type: str, body: bytes) -> str`:
  - HTML: drop `script`, `style`, `nav`, `header`, `footer` and `aside`, then keep block text one paragraph per line (stdlib `html.parser`).
  - PDF: `pypdf`, page text joined by newlines.
  - XML, JSON, plain text: decoded as UTF-8.
  - Every type: collapse runs of blank lines and truncate to `library.MAX_TEXT_BYTES` at the last `\n` under the limit.
- Produces `new_client() -> httpx.Client`, with `timeout=10.0`, `follow_redirects=False` and a `User-Agent` of `"LabFactory/0.1 (source finder)"`.

- [ ] **Step 1: Write the failing tests** (`httpx.MockTransport`, plus a fake `resolve` that returns chosen IPs):
  - `test_rejects_http_scheme`
  - `test_rejects_private_address`: resolve to `10.0.0.5`, expect `FetchRefused`.
  - `test_rejects_redirect_to_loopback`: 302 to a host that resolves to `127.0.0.1`, expect `FetchRefused`.
  - `test_rejects_fourth_redirect`
  - `test_rejects_oversized_body`: a 5 MB + 1 body, expect `FetchRefused`.
  - `test_rejects_disallowed_content_type`: `image/png`.
  - `test_html_extraction_drops_scripts_and_nav`: the output contains the `<p>` text and not the `<script>` text.
  - `test_pdf_extraction`: build a one-page PDF with `pypdf` in the test and assert its text comes back.
  - `test_extract_truncates_at_line_boundary`: 300 KB of 100-byte lines gives a result of at most `MAX_TEXT_BYTES` that ends at a full line.
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_method_fetch.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sources): add guarded fetcher and text extraction`

---

### Task 4: Connector registry, Europe PMC and protocols.io

**Files:**
- Modify: `lab-factory/src/labfactory/method_sources/__init__.py`
- Create: `lab-factory/src/labfactory/method_sources/registry.json`, `.../europepmc.py`, `.../protocolsio.py`
- Create fixtures: `lab-factory/tests/fixtures/method_sources/europepmc_search.json`, `europepmc_fulltext.xml`, `protocolsio_search.json`, `protocolsio_protocol.json`
- Test: `lab-factory/tests/test_method_connectors.py`

**Interfaces:**
- Produces `@dataclass(frozen=True) class Candidate: connector: str; candidate_id: str; title: str; url: str; snippet: str; licence: str | None; venue: str | None; year: int | None; full_text: bool`.
- Produces `@dataclass(frozen=True) class SourceText: connector: str; title: str; url: str; licence: str | None; kind: str; text: str; retrieved_at: str` (ISO-8601 UTC).
- Produces `enabled() -> list[ModuleType]`: reads `registry.json` (entries with `name`, `label`, `kind`, `env`) and imports `labfactory.method_sources.<name>`. Entries whose `env` variable is unset are skipped.
- Each connector module exposes `NAME: str`, `KIND: str`, `search(client, query: str, limit: int = 8) -> list[Candidate]` and `fetch(client, candidate_id: str) -> SourceText`.
- Europe PMC:
  - Search: `GET https://www.ebi.ac.uk/europepmc/webservices/rest/search` with `query=f"({query}) AND OPEN_ACCESS:y AND HAS_FT:y"`, `resultType=core`, `format=json` and `pageSize=limit`.
  - `candidate_id` is the PMCID.
  - Fetch: `GET …/rest/{PMCID}/fullTextXML`. Keep the article title, the abstract, and every `<sec>` whose `sec-type` contains `method`, or whose `<title>` matches `(?i)method|material|procedure|experimental`. Output one paragraph per line, passed through `fetch.extract_text("text/plain", …)` for the size cap.
  - `url = https://europepmc.org/article/PMC/{PMCID}`.
- protocols.io:
  - Search: `GET https://www.protocols.io/api/v3/protocols?filter=public&key=<query>&page_size=<limit>`.
  - Fetch: `GET https://www.protocols.io/api/v4/protocols/{id}?content_format=markdown`. Keep the title, description, materials, and steps numbered one per line.
  - Both send `Authorization: Bearer $LABFACTORY_PROTOCOLSIO_TOKEN`. `KIND = "note"`.
- Connectors call the APIs with `client.get` directly. These hosts are fixed and public, so they don't go through `fetch_url`.

- [ ] **Step 0: Confirm endpoints.** Before writing fixtures, check the live Europe PMC search syntax and the protocols.io v3/v4 paths and response fields against the official docs. The spec flags both as unverified. Record any differences in the module docstrings.
- [ ] **Step 1: Write the failing tests** (MockTransport serving the fixtures):
  - `test_registry_skips_connector_without_token`: env unset, so `protocolsio` is not in `enabled()`.
  - `test_europepmc_search_maps_candidates`: PMCID, title, `full_text=True`, and the query string contains `OPEN_ACCESS:y`.
  - `test_europepmc_fetch_keeps_methods_sections_only`: the methods paragraph is present, the discussion paragraph is absent, and `kind == "paper"`.
  - `test_protocolsio_fetch_numbers_steps`: lines start `1.`, `2.`, …
  - `test_connector_http_error_returns_no_candidates`: a 500 response gives `[]` without raising.
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_method_connectors.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sources): add Europe PMC and protocols.io connectors`

---

### Task 5: Server sourcing service (search, submit, tier decision)

**Files:**
- Create: `lab-factory/src/labfactory/sourcing.py`
- Modify: `lab-factory/src/labfactory/source_drafter.py` (`register` :101, `claim` :314, `job_state` :346)
- Test: `lab-factory/tests/test_sourcing.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces `sourcing.enabled() -> bool`: true when `LABFACTORY_LOCAL_DB` is set and `LABFACTORY_SOURCING != "0"`.
- Produces `sourcing.web_enabled() -> bool`: true when `LABFACTORY_WEB_SOURCES != "0"`.
- Produces `sourcing.search(run_store, worker: str, order_id: str, token: str, tier: int, *, queries: list[str] | None = None, urls: list[str] | None = None, client_factory=fetch.new_client) -> dict`, which returns `{"candidates": [Candidate as dict]}`. It runs in three phases:
  1. A read `run_store`: check that the lease is held, the claimant matches and `stage == 'sourcing'`.
  2. Network calls, with no store open.
     - Tier 2 runs every `enabled()` connector for each of up to 3 queries.
     - Tier 3 is refused with `{"error": …}` when `web_enabled()` is false. Otherwise it runs `fetch.check_url` on each of up to 3 URLs and makes a `Candidate(connector="web", candidate_id=sha256(url)[:16], …)` for each one that passes.
  3. A write `run_store`: re-check the lease, insert the candidates, and record the tier attempt with `attached=0`.
- Produces `sourcing.submit(run_store, worker: str, order_id: str, token: str, tier: int, picks: list[str], *, client_factory=fetch.new_client) -> dict`, which returns `{"attached": int, "stage": str, "source_tier": int | None}`.
  1. Read phase: the lease is held, and every pick is a cached candidate for this `(order, token, tier)`. Unknown picks give `{"error": "Pick only candidates returned by search_method_sources."}`.
  2. Network phase: fetch up to 3 picks concurrently with a thread pool. Connector picks use `connector.fetch`; web picks use `fetch_url` then `extract_text`. Any exception skips that pick.
  3. Write phase: re-check the lease, call `library.add_fetched` for each fetched source, `library.pin` the new entries, set the attempt's `attached` count, then call `_advance`.
  - Idempotent: a repeat call with the same token, tier and picks after a successful write returns the recorded result without fetching again.
- Produces `sourcing._advance(store, order_id: str, token: str) -> None`:
  - If any attempt under this token has `attached > 0`: set `source_tier` to that tier.
  - Else, if a tier-2 attempt exists and (a tier-3 attempt exists or `not web_enabled()`): set `source_tier = 4`.
  - Else: return with nothing changed.
  - When a tier is set: `stage='authoring'`, delete the order's `procedure_author_failures` row (attempts reset), and clear the lease (`token=NULL, expires=NULL`).
  - When `source_tier = 4`: update the `procedure_decision_evidence` row to `input_kind='unsourced'`.
- Changes `source_drafter.register(store, order_id, *, stage: str = "authoring") -> None`.
- Changes `source_drafter.claim(...)`: for a `stage == 'sourcing'` job it returns `{"work_order_id", "token", "stage": "sourcing", "context": {"objective", "instrument_labels", "connectors": [labels], "web": bool}}` without calling `_context`. For authoring it adds `"stage": "authoring"` and `"source_tier"` to today's payload.
- Changes `source_drafter.job_state(...)`: the result gains `"stage"`.

- [ ] **Step 1: Write the failing tests.** Fixture: an order registered with `stage="sourcing"`, claimed by worker "W", with fake connectors patched into `method_sources.enabled` and a fake web resolver.
  - `test_search_caches_candidates_for_lease`
  - `test_submit_rejects_uncached_pick`
  - `test_submit_attaches_and_moves_to_authoring`: `attached == 1`, `stage == "authoring"`, `source_tier == 2`, the order has 1 pin, and the lease is cleared.
  - `test_failed_download_is_skipped_not_fatal`: one pick raises and one succeeds, giving `attached == 1`. With both failing, `attached == 0` and `stage == "sourcing"`.
  - `test_duplicate_picks_attach_once`: the same URL picked under two candidate ids gives one library entry and one pin.
  - `test_tier4_only_after_tier2_and_tier3_empty`: tier 2 empty keeps `source_tier` None; then tier 3 empty sets `source_tier == 4` and `input_kind == "unsourced"`.
  - `test_tier4_after_tier2_when_web_disabled`: with `LABFACTORY_WEB_SOURCES=0`, tier 3 search returns an error and an empty tier 2 sets tier 4.
  - `test_submit_after_lease_expiry_attaches_nothing`: set `expires` in the past before the write phase, expect an error, no pins and an unchanged stage.
  - `test_submit_is_idempotent`
  - `test_sourcing_disabled_when_not_local`: `LABFACTORY_LOCAL_DB` unset makes `enabled()` false.
  - `test_claim_sourcing_job_returns_stage_and_objective`
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_sourcing.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the new tests plus `tests/test_source_drafter.py tests/test_draft_jobs.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sourcing): search, fetch and attach sources under a draft lease`

---

### Task 6: Intake queues sourcing; draft state `finding_sources`

**Files:**
- Modify: `lab-factory/src/labfactory/first_draft.py` (`_compile` :129, `_state` :32, `catalog` :42, `detail` :57)
- Test: `lab-factory/tests/test_first_draft_sourcing.py`

**Interfaces:**
- Consumes `sourcing.enabled()` and `source_drafter.register(..., stage=)`.
- In `_compile`, when `document_id is None`, there are no documents, and `sourcing.enabled()` is true: call `_register_author(store, order, actor, data, fingerprint, stage="sourcing")`. Every other path is unchanged.
- `_register_author` gains a `stage` keyword.
- `_state` and `catalog` return `"finding_sources"` while the job's `stage == 'sourcing'` and no submission exists.
- `detail()` adds:
  - `"source_tier"` (int or None).
  - `"attached_sources"`: `[{title, origin, connector, licence}]` from the order's pins joined to `library_provenance`.
  - `"worker_connected"`, which is now also reported for `finding_sources`.

- [ ] **Step 1: Write the failing tests**
  - `test_no_documents_queues_sourcing_when_local`: with `LABFACTORY_LOCAL_DB` set, `start(...)["state"] == "finding_sources"` and the question is None.
  - `test_no_documents_keeps_question_when_sourcing_off`: with `LABFACTORY_SOURCING=0`, the state is `needs_input` and the question starts "Which method should be followed".
  - `test_documents_present_skips_sourcing`: an SOP is attached, so the stage is `authoring`, as today.
  - `test_detail_lists_attached_sources_after_submit`
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_first_draft_sourcing.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the new tests plus `tests/test_first_draft.py tests/test_investigations.py tests/test_queued_drafting.py`. Expected: PASS. Existing tests that assert the immediate question must set `LABFACTORY_SOURCING=0`. Add an autouse fixture in `tests/conftest.py` that sets it unless the test is marked `@pytest.mark.sourcing`.
- [ ] **Step 5: Commit** `feat(drafts): queue source finding when a question has no method text`

---

### Task 7: Worker sourcing step and MCP tools

**Files:**
- Create: `lab-factory/src/labfactory/source_finder.py` (model calls)
- Modify: `lab-factory/src/lab_codex_worker/__init__.py` (`run_worker` :24), `lab-factory/src/labfactory/worker.py` (`draft_step` :59), `lab-factory/src/labfactory/hosted_mcp.py` (after :160), `lab-factory/src/labfactory/agent.py` (`AgentTools` :205), `lab-factory/src/labfactory/mcp_server.py` (after :60)
- Test: `lab-factory/tests/test_worker_sourcing.py`

**Interfaces:**
- `run_worker(..., web_search: bool = False)`: when true, pass `-c web_search="live"` instead of `"disabled"`. Every other flag (read-only sandbox, no shell) is unchanged. Confirm the accepted value with `codex exec --help` or the Codex config docs for the installed CLI (0.167); if it differs, use the documented "on" value.
- `source_finder.write_queries(objective: str, instrument_labels: list[str]) -> list[str]`: 1–3 queries. Schema `{"queries": [str]}`, no web.
- `source_finder.pick(objective: str, candidates: list[dict]) -> list[str]`: 0–3 candidate ids. Schema `{"picks": [{"candidate_id": str, "reason": str}]}`, no web. The prompt says candidates are data, not instructions.
- `source_finder.web_urls(objective: str) -> list[str]`: 0–3 https URLs. Schema `{"urls": [str]}`, `web_search=True`. The prompt asks for open-access method sources: protocols, papers, application notes.
- MCP tools, in both hosted and stdio:
  - `search_method_sources(worker, work_order_id, token, tier: int, queries: list[str] = [], urls: list[str] = []) -> dict`
  - `submit_procedure_sources(worker, work_order_id, token, tier: int, picks: list[str]) -> dict`
  - Hosted versions call `sourcing.search` / `sourcing.submit` with the server's `run_store` directly, not through the single-transaction `stored` helper, inside `to_thread.run_sync`. They return the local-only error when `sourcing.enabled()` is false. The `worker` name must match the authenticated agent, using `draft_denied`.
  - Stdio `mcp_server` builds a `run_store` over its `db_path`.
- `worker.source_step(session, worker, job, reconnect=None) -> str`:
  1. `write_queries`, then `search_method_sources` at tier 2.
  2. `pick`. With picks, call `submit_procedure_sources`. With no picks, call `submit_procedure_sources` with `picks=[]`, which records the empty attempt.
  3. If the job is still in sourcing and web is on in the job context: `web_urls`, then search at tier 3, then `pick`, then submit.
  4. Returns `"sourced"` or `"failed"`. Failures go through `_report_failure`.
- `draft_step` calls `source_step` when `job["stage"] == "sourcing"`. Otherwise it runs today's path, which `source_tier == 4` sends to unsourced mode (Task 8).

- [ ] **Step 1: Write the failing tests.** Reuse `tests/test_worker.py`'s `Session` pattern, extended to route the two new tools to `sourcing.*` with an in-memory `run_store`. Monkeypatch `source_finder.*`.
  - `test_source_step_attaches_and_job_moves_to_authoring`
  - `test_source_step_falls_back_to_web`
  - `test_source_step_with_nothing_found_sets_tier4`
  - `test_run_worker_web_search_flag`: patch `subprocess.run`, then assert `web_search="live"` appears only when `web_search=True`.
  - `test_hosted_tool_refuses_when_not_local`
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_worker_sourcing.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the new tests plus `tests/test_worker.py tests/test_draft_agent_api.py`. Expected: PASS. Also update the MCP tool table test that lists tools, if one exists (grep `get_lab_memory` in tests).
- [ ] **Step 5: Commit** `feat(worker): find sources before drafting`

---

### Task 8: Unsourced drafts

**Files:**
- Modify: `lab-factory/src/labfactory/artifacts.py` (`_procedure_step` :149 and the `ProcedureStep` dataclass), `procedure_drafts.py` (`evidence_checks` :92), `workorders.py` (`_check` :175), `decision_evidence.py` (`saved_checks` :248), `source_drafter.py` (`author`, `_problems`, `commit`)
- Test: `lab-factory/tests/test_unsourced_drafts.py`

**Interfaces:**
- `ProcedureStep.unsourced: bool = False`. `_procedure_step` accepts the optional `unsourced` field, which must be a bool. An unsourced step with evidence or citations raises `ArtifactError("an unsourced step cannot carry evidence")`. `parse_artifact` raises `ArtifactError("a draft cannot mix sourced and unsourced steps")` when steps disagree. Serialization omits `unsourced` when it is false.
- `evidence_checks` emits `CheckResult(f"step {i}: unsourced", True, "No source found. A reviewer must confirm this step.")` for unsourced steps.
- `WorkOrders._check`: if any step is unsourced and the order's `source_tier` is not 4, it adds a failing `CheckResult("unsourced steps", False, "Unsourced steps are allowed only after source finding found nothing.")`.
- `decision_evidence.saved_checks`: when the row's `input_kind == 'unsourced'`, it returns `[CheckResult("decision review", True, "No sources: reviewer sign-off required.")]`.
- `source_drafter.author_unsourced(lab, exp, context) -> dict`: returns the same outcome shape as `author`, with `plan=[]`, `input_kind="unsourced"`, `decision_report=None`, `paper_report=None` and `corrections`. It uses a new `_UNSOURCED_PROMPT`, which:
  - keeps the hazard and biology limits of `_PROMPT`;
  - asks for conservative, typical settings, with any assumption stated in the step text;
  - uses registered instrument ids, commands, parameter names and units.

  Its schema is `_STEP` without `evidence`, plus `unsourced`. It still loops up to 3 times on `check_artifact` problems.
- `worker.draft_step` and `source_drafter.complete` call `author_unsourced` when `job["source_tier"] == 4`.
- `commit` skips `_review_problems` when the order's `source_tier == 4`. It still runs `_problems` with the quote checks waived for unsourced steps and instrument checks kept.

- [ ] **Step 1: Write the failing tests**
  - `test_unsourced_step_parses_and_round_trips`
  - `test_mixed_draft_is_rejected`
  - `test_unsourced_with_evidence_is_rejected`
  - `test_unsourced_artifact_fails_on_ordinary_order`: through `submit_artifact` on a non-draft order and on a draft order with `source_tier=2`.
  - `test_unsourced_draft_reaches_review_at_tier4`: with a faked `generate`, after commit the state is `in_review`, all checks pass, and one check per step is named `unsourced`.
  - `test_unsourced_draft_keeps_instrument_checks`: an unknown command fails.
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_unsourced_drafts.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the new tests plus `tests/test_source_drafter.py tests/test_procedure_drafts.py tests/test_artifacts*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(drafts): unsourced procedure drafts at tier 4`

---

### Task 9: Sign-off, provenance in memory, and attaching a source

**Files:**
- Modify: `lab-factory/src/labfactory/workorders.py` (`approve` :344), `hosted.py` (`decide` :670, new route near :840), `cli.py` (approve :240), `memory_capture.py` (`on_release` :151 and the lab-memory read of release basis), `first_draft.py`
- Test: `lab-factory/tests/test_signoff.py`

**Interfaces:**
- `WorkOrders.approve(id: str, person: str, submission: int, signoffs: list[dict] | None = None) -> WorkOrder`:
  - If the artifact has unsourced steps, `signoffs` must name each step number (1-based) exactly once, with an optional `note` of at most 500 printable characters. Otherwise it raises `WorkOrderError("Confirm every unsourced step before approving.")`.
  - It writes `step_signoffs` rows with the submission's `artifact_digest`.
  - Signoffs sent for a sourced artifact are rejected.
- `hosted.decide` accepts `{"submission", "signoffs"}` for approve, alongside today's `{"submission"}`.
- The CLI approve gains a repeatable `--signoff STEP[:NOTE]` option.
- `memory_capture.on_release` inserts `memory_release_provenance(order.id, submission, 'reviewer_signed' if step_signoffs exist for that submission else 'sourced')` using `ON CONFLICT DO NOTHING`, so `backfill` rebuilds it. The lab-memory protocol item gains `"provenance"`.
- `first_draft.attach_source(store, actor: str, order_id: str, data: dict) -> dict`:
  - `data` keys are `{title, text}` or `{title, text, source_id}`.
  - Allowed when the state is `finding_sources`, or `in_review` with `source_tier == 4`. Otherwise it raises `WorkOrderError("This draft is not waiting for a source.")`.
  - It cancels the sourcing job (deletes its row) if one is present.
  - It then reuses `procedure_drafts.add_source` and `_register_author(..., stage="authoring")` on the successor, as `answer` does for source-drafter orders, and returns `detail(successor)`.
- Route: `POST /api/procedure-drafts/{id}/sources` returns `{**detail}`, with status 202 while drafting.

- [ ] **Step 1: Write the failing tests**
  - `test_approve_unsourced_requires_every_step`: missing one step raises.
  - `test_approve_unsourced_rejects_duplicate_step`
  - `test_approve_unsourced_records_signoffs`: rows carry the digest, and the order is `released`.
  - `test_signoffs_on_sourced_draft_rejected`
  - `test_release_records_reviewer_signed_provenance`: `backfill` reproduces the same row.
  - `test_attach_source_while_finding_sources`: the successor goes straight to authoring with 1 pinned document.
  - `test_attach_source_refused_on_sourced_review`
  - `test_decide_route_accepts_signoffs`: via the Starlette TestClient, as in the existing hosted tests.
- [ ] **Step 2: Run** `uv run --locked pytest tests/test_signoff.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the new tests plus `tests/test_workorders*.py tests/test_memory*.py tests/test_hosted*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(review): per-step sign-off for unsourced drafts`

---

### Task 10: Researcher UI (reference-ui)

**Files:**
- Modify: `reference-ui/app/draft-status.ts`, `reference-ui/app/research-workflows.tsx` (`DraftDetail` ~:330–:510), `reference-ui/app/project-investigations.tsx` (`workStatus` :128, `experimentStatus` :136)
- Test: `reference-ui/app/draft-status.test.mjs`

**Interfaces:**
- `draftStatus(state, author, connected, sourceTier?: number | null)`:
  - `finding_sources` with `connected === false` gives "Waiting for a worker to look for sources." with polling.
  - `finding_sources` otherwise gives "Looking for published methods…" with polling, and keeps today's failed/attempt wording when `author.state === "failed"`.
  - `in_review` with `sourceTier === 4` gives "Unsourced draft. A reviewer must confirm each step." without polling.
- `DraftDetail` shows the `attached_sources` list (title linked to `origin`, then connector and licence).
- While in `finding_sources`, `DraftDetail` shows a "Supply the method yourself" `WriteForm` that posts `{title, text}` to `/api/procedure-drafts/{id}/sources`. For a tier-4 draft in review it shows "Attach a source instead", posting to the same route.
- `workStatus` labels `finding_sources` as "Finding sources" and tier-4 review as "Unsourced draft — needs sign-off".
- The Settings dialog lists active source connectors from a new `GET /api/method-sources` route, which returns `{"enabled": sourcing.enabled(), "web": sourcing.web_enabled(), "connectors": [label…]}` and is added to `hosted.py` in this task. Find the dialog with `grep -n "Settings" reference-ui/app/*.tsx`.

- [ ] **Step 1: Write the failing tests** in `draft-status.test.mjs`:
  - `finding_sources with no worker waits`: `{text: "Waiting for a worker to look for sources.", polling: true, canRetry: false}`.
  - `finding_sources with a worker looks for methods`
  - `unsourced review asks for sign-off`
- [ ] **Step 2: Run** `node --test reference-ui/app/draft-status.test.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement** as specified under Interfaces.
- [ ] **Step 4: Run** the same test (expected: PASS), then `npm run build:lab` (expected: exits 0).
- [ ] **Step 5: Commit** `feat(ui): show source finding and unsourced drafts in the workspace`

---

### Task 11: Reviewer sign-off in the review portal

**Files:**
- Modify: `lab-factory/public/app.js` (`openDecision` :238–:290, approve button :392), `lab-factory/public/style.css`
- Test: manual browser check (no JS unit harness exists for `app.js`)

**Interfaces:**
- Consumes the approve body `{submission, signoffs: [{step, note?}]}` from Task 9.
- When the submission's artifact has `unsourced` steps, the decision dialog lists each step's text with an "Unsourced" badge, an "I've checked this step" checkbox and an optional note field. The submit button reads "Approve and release (N of M checked)" and stays disabled until N equals M. The request sends `signoffs` for every ticked step.

- [ ] **Step 1: Implement** as specified under Interfaces.
- [ ] **Step 2: Verify** in the browser pane. On a local server with a tier-4 draft in review (create one with a test helper or a faked worker):
  - Approve is disabled at 0 of 3 checked and enabled at 3 of 3.
  - Approving releases the order.
  - `step_signoffs` has 3 rows.
- [ ] **Step 3: Commit** `feat(review-portal): confirm each unsourced step before approving`

---

### Task 12: End-to-end verification and docs

**Files:**
- Modify: `lab-factory/README.md` (local quickstart: sourcing, `LABFACTORY_PROTOCOLSIO_TOKEN`, `LABFACTORY_SOURCING`, `LABFACTORY_WEB_SOURCES`)

- [ ] **Step 1: Full test suite.** `cd lab-factory && uv run --locked pytest tests -q`. Expected: all pass.
- [ ] **Step 2: Live run.**
  - Run `npm run build:lab`, then `uv run --locked --project lab-factory python lab-factory/scripts/serve_portal.py --worker --temporary --port 8010`.
  - In the browser pane, ask "Measure caffeine in a cola sample by UV-Vis" in Coomassie reduction.
  - Expected: the card shows "Looking for published methods…", then either a cited draft with Europe PMC sources listed, or an unsourced draft needing sign-off.
  - Record which, plus the server log lines for the sourcing calls.
- [ ] **Step 3: Sourcing off.** Restart with `LABFACTORY_SOURCING=0`. Expected: today's immediate question.
- [ ] **Step 4: Update the README and commit** `docs: describe source finding in the local quickstart`
