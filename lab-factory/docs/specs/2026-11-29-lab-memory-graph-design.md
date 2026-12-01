# Lab Memory Graph — Design

Status: draft for review · 2026-11-29

## Intent

Each lab gets a persistent memory, shared by every project in the lab and growing with use. Six months in, someone starting an experiment should benefit from everything the lab has already learned: past procedures and analysis apps on the same instruments, how runs with them actually went, what reviewers corrected, and which calibrations and instrument changes apply.

**Why.** General-purpose models have no memory of a lab. Today Lab Factory remembers only inside one project. A procedure released in one project is invisible to the next, even on the same instrument. Calibrations aren't recorded at all, and what reviewers teach the system (rejection reasons) is lost once a draft is replaced. A memory that compounds per lab is the differentiator.

**Who.** Undergrads (the main people running experiments), postdocs and PIs, as in the architecture spec. The PI, as a named *steward* of the lab, is the gate.

## Decisions already made with the product owner

- **Approach A:** the graph lives in the existing database (SQLite locally, Turso hosted), not in a separate graph database or a vector store.
- **Observed vs verified:** anything learned automatically enters the graph as *observed*. Only a lab steward (the PI) can promote it to *verified*. Instrument limits stay code-checked facts, as today.
- **Stale reuse:** when a past procedure or app is built on an instrument or calibration that has since changed, it is still offered, **with a warning** naming what changed, and **the PI decides** whether it may be used.
- **Priorities:** (1) reviewer corrections become lab knowledge; (3) run outcomes flow back to the method and instrument. Supporting these: failures and dead ends, bench deviations, maintenance and incidents, calibrations, reagent lots on calibrations, lab conventions.
- **Open-source tools:** use existing open-source readers instead of writing our own, and never reverse engineer closed software (no decompiling, no getting around logins).

## Goals

1. **Lab-wide scope.** Memory belongs to the lab. A project already belongs to a lab through its root experiment's `lab_id`, so cross-project reuse needs no new project field.
2. **A typed graph.** Nodes and edges stored in the existing database, each with status (`observed` or `verified`), source (what produced it, with a digest), author and time. Typed records for calibrations, runs (outcomes) and notes, so code can check them.
3. **Automatic capture from what already happens:**
   - **Rejection reasons** become an observed `correction` note, linked to the order's instruments and the protocol (work order).
   - **Run receipts** (B12, tabular and honey runs) become `run` nodes. Each records its outcome (`estimated` or `withheld`, plus the result values), the release it ran, the instruments involved and the calibration used, if any.
   - **Released procedures and apps** become `protocol` and `application` nodes. Each records the per-instrument digests and calibration it relied on at release.
   - **Supersession** (`procedure_drafts.previous_order`) becomes a `supersedes` edge, giving lineage across projects.
4. **Manual capture with light effort.** API, CLI and MCP calls to add:
   - a bench **deviation** or **note** on a run
   - a **maintenance or incident** event on an instrument
   - a **calibration** (curve parameters, valid range, standard used, reagent or standard lot and expiry, who performed it, when)
   - a lab **convention**

   All of these enter as observed.
5. **Promotion.** A steward promotes an observed note, correction or convention to verified. Promotion appends a new revision of the lab record that includes it as a `note` document (an existing document kind). That makes it citable by procedures through the existing citation checks, and pinned by work orders like any other lab document. Verified calibrations become the instrument's *current calibration*. A steward can also *dismiss* an observed item (with a reason); it stays in history.
6. **Reuse with warnings.** When an investigation looks for procedures and apps, it also considers released ones from **other projects in the same lab**. A candidate gets warnings if, since its release:
   - its instruments' digests changed (firmware, limits or commands)
   - a maintenance or incident event was recorded on one of its instruments
   - the current verified calibration differs from the one it used

   A candidate from another project with no warnings may be reused directly. One with warnings needs a steward's recorded decision (`allow` or `deny`, with a note) for the target project before it is used. Until then the investigation tells the researcher it is waiting on the PI.
7. **Outcome summaries.** For any protocol, application or instrument: run count, estimated vs withheld counts, the most recent runs, and linked failures. This is read-only aggregation over run nodes.
8. **File importers using open-source readers.** These run behind an optional dependency group, so the core install and the hosted bundle don't grow:
   - **allotropy** (MIT, Benchling) converts supported instrument exports to the Allotrope Simple Model. Formats relevant to this repo's instruments: Thermo Fisher Genesys 30, Genesys on-board, VisionLite (Genesys UV-Vis), NanoDrop, Agilent OpenLab CDS, and Agilent Gen5.
   - **rainbow-api** (LGPL-3.0, used unmodified as a dependency) reads Agilent ChemStation/MassHunter `.D` directories (the repo's 1260 LC and 7890B GC) and Waters `.raw`.

   An imported file becomes an observed `run` node holding the metadata the file states (instrument model or serial, method name, acquisition time, detectors and signals). It is linked to a lab instrument when the steward confirms the match, or automatically when the model matches exactly one lab instrument. The raw file is stored by digest the same way tabular uploads are.
9. **Reading the memory.**
   - HTTP endpoints under `/api/memory/...`
   - CLI commands
   - a read-only MCP tool on both the local and hosted MCP servers, so any agent or assistant can ask "what does this lab know about instrument X?" Observed items are always labeled as not verified.
10. **Steward queue in the reviewer portal.** A minimal panel listing observed items and pending reuse decisions, with promote, dismiss, allow and deny actions. This is the only UI in scope.

## Non-goals (this version)

- Literature (PubMed, OpenAlex) and protocols.io importers. They feed the reference library, not lab memory, and protocols.io needs an API token. They're the next candidates.
- ELN connectors (Benchling, LabArchives, Scispot). These wait until a target lab's ELN is known.
- Embedding or vector search. It may come later as search on top of this graph, never as a source of facts.
- Sample lineage, training sign-offs, cross-project finding conflicts, ranking of trusted sources, empirical per-instrument ranges.
- Real role-based authentication. Stewards are named people, recorded the same way approvals are today. On the public hosted portal this gives accountability, not security, the same as existing approvals.
- Changes to the researcher web UI (`lab-factory/web`) and the EVOLVE app, beyond what the investigation API already returns.

## Anti-goals

- **Unverified memory used as fact.** Observed items never enter drafting context or checks. Only verified items, as lab-record documents, can be cited.
- **Memory that rewrites history.** Nodes are append-only. Promotion, dismissal and decisions are new rows; nothing is edited in place.
- **Silent reuse of stale work.** A cross-project candidate with warnings is never used without a steward decision.
- **A second source of truth.** The graph is derived from and linked to existing records (orders, submissions, receipts, lab revisions) by id and digest, never copied loosely.
- **Vendor lock-in or closed-format reverse engineering.** Importers use the open-source readers above. Formats they don't support are uploaded as CSV, as today.

## Constraints

- Python ≥ 3.11, the existing `Store` and its migration pattern (`_SCHEMA` plus `_initialize_schema`). Existing databases must upgrade in place.
- Must work on Turso. Use standard SQLite only (recursive CTEs are fine); no extensions.
- Existing tests must keep passing (`uv run --locked pytest tests` in `lab-factory/`).
- Importer dependencies are optional (for example `labfactory[importers]`). Without them, importer endpoints answer with a clear "not installed" error, and everything else works.
- The memory layer must not slow down existing request paths noticeably. Capture hooks are single inserts inside the existing transactions.

## Approaches considered

- **A. Graph tables in the existing database (chosen).** Node and edge tables, plus typed tables, in the same store. It keeps one source of truth, the same digests and provenance, and deploys unchanged on Turso. The cost: graph queries are written as SQL with recursive CTEs, which are wordier than a graph query language.
- **B. A separate graph database (Neo4j, Kuzu).** Better graph queries, but a second store beside a serverless deployment. Releases would pin records across two systems, which weakens traceability.
- **C. Embedding/vector memory.** Good fuzzy recall, but what it recalls can't be checked by code, which conflicts with "every answer is traceable." Deferred to a possible later search layer on top of A.

## Design

### Data model (new tables)

- `memory_nodes(id, lab_id, kind, ref, status, source_kind, source_ref, source_digest, body, actor, created_at)`
  - `kind`: one of `instrument`, `protocol`, `application`, `run`, `calibration`, `note`, `maintenance`, `convention`, `person`
  - `ref`: the id of the underlying record when one exists (instrument id, work order id, receipt id)
  - `status`: `observed`, `verified`, `dismissed` or `retired`, derived from the latest row in `memory_reviews` (see below)
  - Note subtypes (`correction`, `deviation`, `failure`, `general`) go in `body`
- `memory_edges(src, dst, kind, created_at)`, with these kinds:
  - `uses_instrument`
  - `ran`: run → protocol or application
  - `calibrated_with`: run → calibration
  - `about`: note → any node
  - `supersedes`
  - `derived_from`: application → protocol
  - `performed_by`: → person
  - `in_project`: carries the project id in `ref`
- `memory_reviews(node_id, decision, actor, note, lab_revision, at)`: promote, dismiss and retire decisions, append-only. A node's status is its latest review, or `observed` if it has none.
- `memory_release_basis(resource_id, submission, instrument_id, instrument_digest, calibration_node)`: what a release relied on, captured at release. `submission` is null for drift apps.
- `memory_reuse_decisions(resource_id, target_project, decision, warnings_digest, actor, note, at)`
- `memory_stewards(lab_id, person, added_by, at)`. The first steward of a lab is added through the CLI or the API with no existing steward required. After that, only stewards may add stewards.

The builder may adjust names and normalize differently, as long as the append-only, status and provenance rules hold.

### Capture points (hooks into existing code)

- `WorkOrders.approve` records `memory_release_basis` and creates or updates the protocol or application node. A per-instrument digest is the canonical digest of that instrument's record in the pinned lab revision.
- `WorkOrders.reject` creates an observed correction note `about` the protocol node, carrying the reason.
- The B12, tabular and honey run paths create a run node from the receipt. The existing B12 `CALIBRATION` constant is seeded as an observed calibration node so B12 runs link to it.
- Procedure supersession creates a `supersedes` edge.
- Backfill: on upgrade, a one-time pass builds nodes from existing released orders, rejections and receipts, so current databases start with memory. A local database runs it when first opened; a hosted database never runs it inside a request, and an operator runs `labfactory memory backfill --hosted` once.

### Reuse

The candidate pools in `investigations.py` are widened, behind a small function in the new memory module, to add released procedures and apps from other projects whose root experiment has the same `lab_id`. Each such candidate carries `origin_project`, `warnings: [...]` and `reuse: allowed | needs_decision | denied`. The investigation flow:
- treats `allowed` like a same-project resource
- answers `needs_decision` with a researcher-facing status naming the warnings and that the PI must decide
- drops `denied` candidates

Same-project behavior is unchanged.

### Drafting

Verified notes are lab `note` documents, so they reach procedure drafting through the existing lab context path, with no special handling. The builder should confirm the existing drafter includes lab documents of kind `note` and passes them to citation checks.

### Interfaces

- HTTP, under `/api/memory`:
  - read: lab overview, node detail with neighbors, outcome summary, steward queue
  - write: add note, maintenance or convention; add calibration; promote or dismiss; reuse decision; add steward; import file
- CLI: `labfactory memory ...`, mirroring the HTTP endpoints.
- MCP: one read tool, `get_lab_memory(lab_id, node?, kind?)`, on both servers. Write tools for notes and deviations are optional.
- Portal: a steward queue panel in `lab-factory/public`.

### Open-source tools used

| Tool | License | Use |
| --- | --- | --- |
| allotropy | MIT | Instrument exports (Genesys/VisionLite UV-Vis, OpenLab CDS, NanoDrop) to ASM JSON for run import |
| rainbow-api | LGPL-3.0 | Agilent `.D` and Waters `.raw` metadata for run import |
| SQLite / libSQL (Turso) | public domain / MIT | Graph storage and recursive traversal |
| existing: Starlette, MCP SDK, httpx | various | API, MCP tool |

### Decided by the product owner after the builder check

- **Shared and built-in labs don't share memory across projects.** The default `research-workspace` and the built-in labs (`tabular-workspace` and the simulated B12 and honey labs) keep memory per project only. They take no stewards and no hand-added items, so nothing in them becomes verified lab memory. Cross-project reuse applies only to projects in a registered, non-built-in lab. A seeded demo lab with two projects shows cross-project reuse.
- **Calibrations are informational in this version.** They are recorded, linked to runs, and drive reuse warnings, including warnings for an expired reagent or standard lot. They do not change what B12, honey or tabular analysis compute, and they do not withhold results.

### Calls made after the builder check (author's calls, open to correction)

- **Which lab a node belongs to.** It comes from the *project*, meaning the root experiment's `lab_id` reached through the order's research context or `research_app_projects`. It does not come from the order's pinned lab: tabular, honey and B12 orders are pinned to built-in labs (`tabular-workspace` and the simulated labs) that have no instruments. A node whose project can't be resolved falls back to the pinned lab.
- **Applications include drift apps.** A drift request (`APP-`/`PLOT-`) becomes an `application` node when it reaches `ready`. Approved `analysis_app` orders become one at approval. Their release basis comes from the instruments named in the app's context snapshot. The key in `memory_release_basis` and `memory_reuse_decisions` is a generic `resource_id`, either a work order id or a drift request id, not `work_order_id`.
- **Verified notes survive full-lab writes.** Promoted notes are lab `note` documents with a reserved id prefix (`memory:`). `Store.put_lab` carries the latest revision's `memory:` documents into any incoming lab that omits them, so `honey_service`, the tabular intake, `PUT /api/context/lab` and the CLI never drop verified knowledge. Comparisons of an inline lab against the stored one (`first_draft`) ignore `memory:` documents.
- **A reuse `allow` is tied to the warnings it covered.** The decision stores a digest of the warning set. If the warnings change later (a new instrument change, maintenance or calibration), the candidate goes back to `needs_decision`.
- **Verified items can be retired.** A steward can *retire* a verified note or calibration, with a reason. For a note, this appends a lab revision without that document. Releases that already cite it keep their pinned revision, since records are immutable. Reusing such a release adds a warning: "cites retired lab note".

## Left to the builder

- Exact table and column names, indexes, and module layout (suggested: `labfactory/memory.py` plus `labfactory/memory_import.py`).
- Response shapes for the endpoints, following existing API conventions.
- Which file-metadata fields to keep per format, and how to map an imported instrument model to a lab instrument.
- Test fixtures for the importers. Use the readers' own published sample files where licenses permit, or synthetic minimal files. Importer tests skip cleanly when the optional dependencies are absent.
- Portal panel layout, following the existing portal style.
