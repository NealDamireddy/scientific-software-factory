"""SQLite storage for immutable lab and experiment revisions."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
import sqlite3

from .context import (
    ContextError, Experiment, Lab, canonical_digest, canonical_json,
    experiment_from_dict, lab_from_dict, to_dict,
)


@dataclass(frozen=True)
class Revision:
    number: int
    digest: str


class NotFound(LookupError):
    """The requested record or revision does not exist."""


class TransactionLost(sqlite3.OperationalError):
    """The open transaction ended inside a savepoint, so its earlier writes are gone too."""


_SCHEMA = {
    "research_app_projects": """
    CREATE TABLE IF NOT EXISTS research_app_projects (app_id TEXT PRIMARY KEY, project_id TEXT NOT NULL)""",
    "research_investigations": """
    CREATE TABLE IF NOT EXISTS research_investigations (
        id TEXT PRIMARY KEY, actor TEXT NOT NULL, request_digest TEXT NOT NULL,
        project_id TEXT NOT NULL, context_id TEXT UNIQUE, result TEXT NOT NULL
    )""",
    "research_project_history": "CREATE INDEX IF NOT EXISTS research_project_history ON research_investigations(project_id)",
    "research_project_info": """
    CREATE TABLE IF NOT EXISTS research_project_info (project_id TEXT PRIMARY KEY, hypothesis TEXT NOT NULL)""",
    "research_experiments": """
    CREATE TABLE IF NOT EXISTS research_experiments (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL, question TEXT NOT NULL,
        finding TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL, request_digest TEXT NOT NULL
    )""",
    "research_experiments_by_project": "CREATE INDEX IF NOT EXISTS research_experiments_by_project ON research_experiments(project_id)",
    "research_experiment_requests": """
    CREATE TABLE IF NOT EXISTS research_experiment_requests (
        request_id TEXT PRIMARY KEY REFERENCES research_investigations(id),
        experiment_id TEXT NOT NULL REFERENCES research_experiments(id)
    )""",
    "research_requests_by_experiment": "CREATE INDEX IF NOT EXISTS research_requests_by_experiment ON research_experiment_requests(experiment_id)",
    "research_experiment_resources": """
    CREATE TABLE IF NOT EXISTS research_experiment_resources (
        experiment_id TEXT NOT NULL REFERENCES research_experiments(id), resource_id TEXT NOT NULL,
        PRIMARY KEY (experiment_id, resource_id)
    )""",
    "drift_requests": """
    CREATE TABLE IF NOT EXISTS drift_requests (
        id TEXT PRIMARY KEY, actor TEXT NOT NULL, request_digest TEXT NOT NULL, objective TEXT NOT NULL,
        contexts TEXT NOT NULL, status TEXT NOT NULL, worker TEXT, turn INTEGER NOT NULL DEFAULT 1,
        html TEXT, artifact_digest TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    "drift_turns": """
    CREATE TABLE IF NOT EXISTS drift_turns (
        request_id TEXT NOT NULL REFERENCES drift_requests(id), turn INTEGER NOT NULL,
        worker TEXT NOT NULL, submission TEXT NOT NULL, answer TEXT, answered_by TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(request_id, turn)
    )""",
    "analysis_claims": """
    CREATE TABLE IF NOT EXISTS analysis_claims (request_id TEXT PRIMARY KEY, expires INTEGER NOT NULL)""",
    "records": """
    CREATE TABLE IF NOT EXISTS records (
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        number INTEGER NOT NULL,
        digest TEXT NOT NULL,
        body TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (kind, id, number)
    )
    """,
    "work_orders": """
    CREATE TABLE IF NOT EXISTS work_orders (
        id TEXT NOT NULL PRIMARY KEY,
        experiment_id TEXT NOT NULL, experiment_revision INTEGER NOT NULL,
        lab_id TEXT NOT NULL, lab_revision INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('procedure','run_plan','analysis_app')),
        objective TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('open','in_progress','in_review','released')),
        worker TEXT, released_submission INTEGER,
        FOREIGN KEY (id, released_submission) REFERENCES submissions(work_order_id, number)
    )
    """,
    "submissions": """
    CREATE TABLE IF NOT EXISTS submissions (
        work_order_id TEXT NOT NULL REFERENCES work_orders(id), number INTEGER NOT NULL,
        worker TEXT NOT NULL, artifact TEXT NOT NULL, artifact_digest TEXT NOT NULL,
        results TEXT NOT NULL, passed INTEGER NOT NULL CHECK (passed IN (0,1)),
        submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (work_order_id, number)
    )
    """,
    "events": """
    CREATE TABLE IF NOT EXISTS events (
        work_order_id TEXT NOT NULL REFERENCES work_orders(id), event TEXT NOT NULL,
        actor TEXT NOT NULL, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        submission INTEGER, note TEXT NOT NULL,
        FOREIGN KEY (work_order_id, submission) REFERENCES submissions(work_order_id, number)
    )
    """,
    "events_by_order": "CREATE INDEX IF NOT EXISTS events_by_order ON events(work_order_id)",
    "procedure_drafts": """
    CREATE TABLE IF NOT EXISTS procedure_drafts (
        work_order_id TEXT PRIMARY KEY REFERENCES work_orders(id),
        previous_order TEXT UNIQUE REFERENCES procedure_drafts(work_order_id),
        demo INTEGER NOT NULL CHECK (demo IN (0,1))
    )
    """,
    "automatic_procedures": """
    CREATE TABLE IF NOT EXISTS automatic_procedures (
        work_order_id TEXT PRIMARY KEY REFERENCES procedure_drafts(work_order_id),
        actor TEXT NOT NULL, request_id TEXT NOT NULL, request_digest TEXT NOT NULL,
        plan TEXT NOT NULL, question_step INTEGER, UNIQUE(actor, request_id)
    )
    """,
    "procedure_author_jobs": """
    CREATE TABLE IF NOT EXISTS procedure_author_jobs (
        work_order_id TEXT PRIMARY KEY REFERENCES automatic_procedures(work_order_id),
        token TEXT, expires INTEGER,
        stage TEXT NOT NULL DEFAULT 'authoring', source_tier INTEGER
    )
    """,
    "procedure_source_candidates": """
    CREATE TABLE IF NOT EXISTS procedure_source_candidates (
        work_order_id TEXT NOT NULL, token TEXT NOT NULL, tier INTEGER NOT NULL,
        candidate_id TEXT NOT NULL, connector TEXT NOT NULL, url TEXT, title TEXT, snippet TEXT, licence TEXT,
        PRIMARY KEY (work_order_id, token, candidate_id)
    )
    """,
    "procedure_source_attempts": """
    CREATE TABLE IF NOT EXISTS procedure_source_attempts (
        work_order_id TEXT NOT NULL, token TEXT NOT NULL, tier INTEGER NOT NULL,
        attached INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (work_order_id, token, tier)
    )
    """,
    "library_provenance": """
    CREATE TABLE IF NOT EXISTS library_provenance (
        entry_id INTEGER PRIMARY KEY REFERENCES library_entries(id),
        connector TEXT, licence TEXT, retrieved_at TEXT
    )
    """,
    "step_signoffs": """
    CREATE TABLE IF NOT EXISTS step_signoffs (
        work_order_id TEXT NOT NULL, submission INTEGER NOT NULL, artifact_digest TEXT NOT NULL,
        step INTEGER NOT NULL, reviewer TEXT NOT NULL, note TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (work_order_id, submission, step)
    )
    """,
    "memory_release_provenance": """
    CREATE TABLE IF NOT EXISTS memory_release_provenance (
        resource_id TEXT NOT NULL, submission INTEGER NOT NULL,
        provenance TEXT NOT NULL CHECK (provenance IN ('sourced', 'reviewer_signed')),
        PRIMARY KEY (resource_id, submission)
    )
    """,
    "procedure_author_failures": """
    CREATE TABLE IF NOT EXISTS procedure_author_failures (
        work_order_id TEXT PRIMARY KEY REFERENCES work_orders(id), attempts INTEGER NOT NULL,
        error TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "procedure_author_claims": """
    CREATE TABLE IF NOT EXISTS procedure_author_claims (
        work_order_id TEXT PRIMARY KEY REFERENCES procedure_author_jobs(work_order_id),
        worker TEXT NOT NULL, claimed_at INTEGER NOT NULL
    )
    """,
    "procedure_decision_evidence": """
    CREATE TABLE IF NOT EXISTS procedure_decision_evidence (
        work_order_id TEXT PRIMARY KEY REFERENCES procedure_author_jobs(work_order_id),
        plan TEXT, input_kind TEXT, artifact_digest TEXT, review TEXT
    )
    """,
    "procedure_paper_reviews": """
    CREATE TABLE IF NOT EXISTS procedure_paper_reviews (
        work_order_id TEXT NOT NULL REFERENCES procedure_author_jobs(work_order_id),
        artifact_digest TEXT NOT NULL, report TEXT NOT NULL, corrections TEXT NOT NULL,
        PRIMARY KEY(work_order_id, artifact_digest)
    )
    """,
    "reference_briefs": """
    CREATE TABLE IF NOT EXISTS reference_briefs (
        work_order_id TEXT PRIMARY KEY REFERENCES work_orders(id),
        snapshot TEXT NOT NULL
    )
    """,
    "work_order_briefings": """
    CREATE TABLE IF NOT EXISTS work_order_briefings (
        work_order_id TEXT PRIMARY KEY REFERENCES work_orders(id), briefing TEXT NOT NULL
    )
    """,
    "library_texts": """
    CREATE TABLE IF NOT EXISTS library_texts (digest TEXT PRIMARY KEY, text TEXT NOT NULL)
    """,
    "library_entries": """
    CREATE TABLE IF NOT EXISTS library_entries (
        id INTEGER PRIMARY KEY, source_id TEXT NOT NULL, scope TEXT NOT NULL, revision INTEGER NOT NULL,
        kind TEXT NOT NULL, title TEXT NOT NULL, origin TEXT NOT NULL,
        text_digest TEXT NOT NULL REFERENCES library_texts(digest), contributed_by TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (source_id, scope, revision)
    )
    """,
    "work_order_library": """
    CREATE TABLE IF NOT EXISTS work_order_library (
        work_order_id TEXT NOT NULL REFERENCES work_orders(id), document_id TEXT NOT NULL,
        entry_id INTEGER NOT NULL REFERENCES library_entries(id), position INTEGER NOT NULL,
        PRIMARY KEY (work_order_id, document_id)
    )
    """,
    "b12_readings": """
    CREATE TABLE IF NOT EXISTS b12_readings (
        id INTEGER PRIMARY KEY, work_order_id TEXT NOT NULL REFERENCES work_orders(id),
        readings TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "b12_readings_by_order": "CREATE INDEX IF NOT EXISTS b12_readings_by_order ON b12_readings(work_order_id)",
    "b12_results": """
    CREATE TABLE IF NOT EXISTS b12_results (
        reading_id INTEGER PRIMARY KEY REFERENCES b12_readings(id),
        work_order_id TEXT NOT NULL, submission INTEGER NOT NULL,
        receipt TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (work_order_id, submission) REFERENCES submissions(work_order_id, number)
    )
    """,
    "tabular_files": """
    CREATE TABLE IF NOT EXISTS tabular_files (digest TEXT PRIMARY KEY, local_text TEXT)
    """,
    "tabular_intakes": """
    CREATE TABLE IF NOT EXISTS tabular_intakes (
        work_order_id TEXT PRIMARY KEY REFERENCES work_orders(id),
        profile TEXT NOT NULL, batch TEXT NOT NULL
    )
    """,
    "tabular_requests": """
    CREATE TABLE IF NOT EXISTS tabular_requests (
        actor TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
        work_order_id TEXT NOT NULL REFERENCES work_orders(id), PRIMARY KEY (actor, request_id)
    )
    """,
    "tabular_batch_controls": """
    CREATE TABLE IF NOT EXISTS tabular_batch_controls (
        work_order_id TEXT NOT NULL REFERENCES work_orders(id), csv_digest TEXT NOT NULL,
        control_digest TEXT NOT NULL, PRIMARY KEY (work_order_id, csv_digest)
    )
    """,
    "tabular_controls": """
    CREATE TABLE IF NOT EXISTS tabular_controls (
        work_order_id TEXT NOT NULL REFERENCES work_orders(id), edition INTEGER NOT NULL,
        value TEXT NOT NULL, actor TEXT NOT NULL, PRIMARY KEY (work_order_id, edition)
    )
    """,
    "tabular_reports": """
    CREATE TABLE IF NOT EXISTS tabular_reports (
        work_order_id TEXT NOT NULL, submission INTEGER NOT NULL, edition INTEGER NOT NULL,
        report TEXT NOT NULL, PRIMARY KEY (work_order_id, submission), UNIQUE(work_order_id, edition),
        FOREIGN KEY (work_order_id, submission) REFERENCES submissions(work_order_id, number),
        FOREIGN KEY (work_order_id, edition) REFERENCES tabular_controls(work_order_id, edition)
    )
    """,
    "tabular_runs": """
    CREATE TABLE IF NOT EXISTS tabular_runs (
        id INTEGER PRIMARY KEY, work_order_id TEXT NOT NULL, submission INTEGER NOT NULL,
        batch_digest TEXT NOT NULL, actor TEXT NOT NULL, receipt TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(work_order_id, submission, batch_digest, actor),
        FOREIGN KEY (work_order_id, submission) REFERENCES submissions(work_order_id, number)
    )
    """,
    "honey_runs": """
    CREATE TABLE IF NOT EXISTS honey_runs (
        id INTEGER PRIMARY KEY, work_order_id TEXT NOT NULL, submission INTEGER NOT NULL,
        actor TEXT NOT NULL, readings_digest TEXT NOT NULL, receipt TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(work_order_id, submission, actor, readings_digest),
        FOREIGN KEY (work_order_id, submission) REFERENCES submissions(work_order_id, number)
    )
    """,
    "memory_nodes": """
    CREATE TABLE IF NOT EXISTS memory_nodes (
        id TEXT PRIMARY KEY, lab_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('instrument','protocol','application','run','calibration','note','maintenance','convention','person')),
        ref TEXT, project_id TEXT, source_kind TEXT NOT NULL, source_ref TEXT NOT NULL, source_digest TEXT,
        body TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "memory_nodes_lab": "CREATE INDEX IF NOT EXISTS memory_nodes_lab ON memory_nodes(lab_id, kind, ref)",
    "memory_edges": """
    CREATE TABLE IF NOT EXISTS memory_edges (
        src TEXT NOT NULL REFERENCES memory_nodes(id), dst TEXT NOT NULL REFERENCES memory_nodes(id),
        kind TEXT NOT NULL CHECK (kind IN ('uses_instrument','ran','calibrated_with','calibrates','about','supersedes','derived_from','performed_by','in_project')),
        ref TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (src, dst, kind, ref)
    )
    """,
    "memory_edges_dst": "CREATE INDEX IF NOT EXISTS memory_edges_dst ON memory_edges(dst, kind)",
    "memory_reviews": """
    CREATE TABLE IF NOT EXISTS memory_reviews (
        id INTEGER PRIMARY KEY, node_id TEXT NOT NULL REFERENCES memory_nodes(id),
        decision TEXT NOT NULL CHECK (decision IN ('verified','dismissed','retired')),
        actor TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', lab_revision INTEGER,
        at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "memory_reviews_node": "CREATE INDEX IF NOT EXISTS memory_reviews_node ON memory_reviews(node_id, id)",
    "memory_stewards": """
    CREATE TABLE IF NOT EXISTS memory_stewards (
        lab_id TEXT NOT NULL, person TEXT NOT NULL, added_by TEXT NOT NULL,
        at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (lab_id, person)
    )
    """,
    "memory_release_basis": """
    CREATE TABLE IF NOT EXISTS memory_release_basis (
        resource_id TEXT NOT NULL, submission INTEGER, instrument_id TEXT NOT NULL,
        instrument_digest TEXT, calibration_node TEXT,
        recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (resource_id, instrument_id)
    )
    """,
    "memory_reuse_decisions": """
    CREATE TABLE IF NOT EXISTS memory_reuse_decisions (
        id INTEGER PRIMARY KEY, resource_id TEXT NOT NULL, target_project TEXT NOT NULL,
        decision TEXT NOT NULL CHECK (decision IN ('allow','deny')), warnings_digest TEXT,
        actor TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "memory_reuse_requests": """
    CREATE TABLE IF NOT EXISTS memory_reuse_requests (
        resource_id TEXT NOT NULL, target_project TEXT NOT NULL, requested_by TEXT NOT NULL,
        at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (resource_id, target_project)
    )
    """,
    "memory_files": """
    CREATE TABLE IF NOT EXISTS memory_files (
        digest TEXT PRIMARY KEY, name TEXT, size INTEGER, data BLOB NOT NULL
    )
    """,
    "worker_heartbeats": """
    CREATE TABLE IF NOT EXISTS worker_heartbeats (worker TEXT PRIMARY KEY, seen_at INTEGER NOT NULL)""",
}


def _record_data(record: Lab | Experiment) -> dict:
    try:
        return to_dict(record)
    except (TypeError, ValueError) as exc:
        raise ContextError(f"invalid context record: {exc}") from exc


class Store:
    storage_errors = (sqlite3.Error,)
    omit_optional_writes = False
    attempted_optional_write = False
    # Replay history into lab memory when its tables are first created. A local
    # file does this in milliseconds; hosted stores turn it off (see _RequestStore).
    backfill_memory_on_open = True

    def include_optional_write(self) -> bool:
        """Register an optional write that a capacity-limited snapshot may omit on replay."""
        if self.omit_optional_writes:
            return False
        self.attempted_optional_write = True
        return True

    def __init__(self, path: str | os.PathLike):
        self._after_commit: list[Callable[[], None]] = []
        self.connection = sqlite3.connect(path, isolation_level=None, timeout=5.0)
        self.connection.row_factory = sqlite3.Row
        try:
            self._initialize_schema()
        except BaseException:
            self.close()
            raise

    def _initialize_schema(self) -> None:
        self.connection.execute("PRAGMA foreign_keys = ON")
        existing = {row["name"]: row["sql"] for row in self.connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'index')"
        )}
        legacy_orders = "work_orders" in existing and "'analysis_app'" not in existing["work_orders"]
        self._add_missing_columns()
        if _SCHEMA.keys() <= existing.keys() and not legacy_orders:
            return
        # SQLite requires a table rebuild to widen a CHECK constraint. Leave all
        # child tables in place, including their references and history cursors.
        if legacy_orders:
            self.connection.execute("PRAGMA foreign_keys = OFF")
        try:
            with self.transaction() as connection:
                if legacy_orders:
                    current = connection.execute(
                        "SELECT sql FROM sqlite_master WHERE name='work_orders' AND type='table'"
                    ).fetchone()
                    if current and "'analysis_app'" not in current["sql"]:
                        connection.execute(_SCHEMA["work_orders"].replace(
                            "IF NOT EXISTS work_orders (", "work_orders_b12_upgrade (", 1,
                        ))
                        columns = ("rowid,id,experiment_id,experiment_revision,lab_id,lab_revision,"
                                   "kind,objective,status,worker,released_submission")
                        connection.execute(f"INSERT INTO work_orders_b12_upgrade ({columns}) "
                                           f"SELECT {columns} FROM work_orders")
                        connection.execute("DROP TABLE work_orders")
                        connection.execute("ALTER TABLE work_orders_b12_upgrade RENAME TO work_orders")
                for statement in _SCHEMA.values():
                    connection.execute(statement)
                if "research_experiment_requests" not in existing:
                    from .research_experiments import migrate_requests
                    migrate_requests(connection)
                if "memory_nodes" not in existing and self.backfill_memory_on_open:
                    from .memory_capture import backfill
                    backfill(self)
                if legacy_orders and connection.execute("PRAGMA foreign_key_check").fetchone():
                    raise RuntimeError("Lab database upgrade found an invalid foreign key")
        finally:
            if legacy_orders:
                self.connection.execute("PRAGMA foreign_keys = ON")

    def _add_missing_columns(self) -> None:
        """Add columns introduced after a table was first created (runs on every open)."""
        wanted = {"procedure_author_jobs": {
            "stage": "TEXT NOT NULL DEFAULT 'authoring'", "source_tier": "INTEGER",
        }}

        def present(table: str) -> set[str]:
            return {row["name"] for row in self.connection.execute(f"PRAGMA table_info({table})")}

        for table, columns in wanted.items():
            existing = present(table)
            if not existing or columns.keys() <= existing:
                continue  # not created yet (_SCHEMA adds it with the columns) or already current
            # Several requests may open an old database at once: hold the write
            # lock and re-read the columns so only one of them adds each column.
            with self.transaction():
                current = present(table)
                for name, definition in columns.items():
                    if name in current:
                        continue
                    try:
                        self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                    except sqlite3.OperationalError as error:
                        if "duplicate column name" not in str(error):
                            raise

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self) -> None:
        self.connection.close()

    def reference_brief(self, work_order_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT snapshot FROM reference_briefs WHERE work_order_id=?", (work_order_id,)
        ).fetchone()
        return json.loads(row["snapshot"]) if row is not None else None

    def after_commit(self, operation: Callable[[], None]) -> None:
        """Run a database-only follow-up once the current write transaction succeeds."""
        self._after_commit.append(operation)

    def _run_after_commit(self) -> None:
        pending, self._after_commit = self._after_commit, []
        for operation in pending:
            operation()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if self.connection.in_transaction:
            # Context seeding and creating its first order form one atomic write.
            pending = len(self._after_commit)
            self.connection.execute("SAVEPOINT nested_store_write")
            try:
                yield self.connection
            except BaseException:
                del self._after_commit[pending:]
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK TO nested_store_write")
                raise
            finally:
                if self.connection.in_transaction:
                    self.connection.execute("RELEASE nested_store_write")
            return
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            with self.connection:
                yield self.connection
        except BaseException:
            self._after_commit.clear()
            raise
        self._run_after_commit()

    @contextmanager
    def read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Read one committed snapshot without reserving the write lock."""
        self.connection.execute("BEGIN")
        with self.connection:
            yield self.connection

    @contextmanager
    def savepoint(self, name: str) -> Iterator[sqlite3.Connection]:
        """Inside an open transaction, undo only this block's writes if it raises.

        A hosted request marks itself rollback-only when a joined transaction
        fails. The savepoint has already undone this block, so that mark is
        cleared and the rest of the transaction can still commit.
        """
        rollback_only = getattr(self, "_rollback_only", False)
        self.connection.execute(f"SAVEPOINT {name}")
        try:
            yield self.connection
        except BaseException:
            try:
                self.connection.execute(f"ROLLBACK TO {name}")
            except self.storage_errors as exc:
                raise TransactionLost(f"The transaction ended inside savepoint {name}") from exc
            if hasattr(self, "_rollback_only"):
                self._rollback_only = rollback_only
            self.connection.execute(f"RELEASE {name}")
            raise
        self.connection.execute(f"RELEASE {name}")

    def _append_revision(self, kind: str, record_id: str, data: dict) -> Revision:
        latest = self.connection.execute(
            "SELECT number, digest FROM records WHERE kind = ? AND id = ? "
            "ORDER BY number DESC LIMIT 1", (kind, record_id),
        ).fetchone()
        fingerprint = canonical_digest(data)
        if latest is not None and latest["digest"] == fingerprint:
            return Revision(latest["number"], fingerprint)
        number = 1 if latest is None else latest["number"] + 1
        self.connection.execute(
            "INSERT INTO records (kind, id, number, digest, body) VALUES (?, ?, ?, ?, ?)",
            (kind, record_id, number, fingerprint, canonical_json(data)),
        )
        return Revision(number, fingerprint)

    def _read_revision(self, kind: str, record_id: str, number: int | None) -> tuple[dict, Revision]:
        sql = "SELECT number, digest, body FROM records WHERE kind = ? AND id = ? "
        if number is None:
            row = self.connection.execute(sql + "ORDER BY number DESC LIMIT 1", (kind, record_id))
        else:
            row = self.connection.execute(sql + "AND number = ?", (kind, record_id, number))
        result = row.fetchone()
        if result is None:
            revision = "" if number is None else f" revision {number}"
            raise NotFound(f"unknown {kind} {record_id}{revision}")
        return json.loads(result["body"]), Revision(result["number"], result["digest"])

    def put_lab(self, lab: Lab, *, memory_documents: bool = False) -> Revision:
        """Save a lab revision.

        Documents whose id starts with ``memory:`` are verified lab memory. Only
        memory.promote and memory.retire change them (``memory_documents=True``).
        Every other write ignores the ones it is given and keeps the current
        set, so a stale or edited lab file can neither forge one nor bring back
        a retired one.
        """
        data = _record_data(lab)
        with self.transaction():
            if not memory_documents:
                latest = self.connection.execute(
                    "SELECT body FROM records WHERE kind = 'lab' AND id = ? ORDER BY number DESC LIMIT 1",
                    (data["id"],)).fetchone()
                current = [d for d in json.loads(latest["body"])["documents"] if d["id"].startswith("memory:")
                           ] if latest is not None else []
                data = {**data, "documents": [
                    *(d for d in data["documents"] if not d["id"].startswith("memory:")), *current]}
            validated = lab_from_dict(data)
            return self._append_revision("lab", validated.id, to_dict(validated))

    def get_lab(self, lab_id: str, number: int | None = None) -> tuple[Lab, Revision]:
        data, revision = self._read_revision("lab", lab_id, number)
        return lab_from_dict(data), revision

    def lab_for_experiment(self, exp: Experiment, number: int | None = None) -> tuple[Lab, Revision]:
        """Load the selected lab revision and validate the experiment's instrument references."""
        try:
            lab, revision = self.get_lab(exp.lab_id, number)
        except NotFound as exc:
            raise ContextError(str(exc)) from exc
        for instrument_id in exp.instrument_ids:
            if lab.instrument(instrument_id) is None:
                raise ContextError(f"unknown instrument {instrument_id} in lab {lab.id} revision {revision.number}")
        return lab, revision

    def put_experiment(self, exp: Experiment, *, allow_unassigned: bool = False) -> Revision:
        validated = experiment_from_dict(_record_data(exp), allow_unassigned=allow_unassigned)
        with self.transaction():
            self.lab_for_experiment(validated)
            return self._append_revision("experiment", validated.id, to_dict(validated))

    def get_experiment(
        self, experiment_id: str, number: int | None = None,
    ) -> tuple[Experiment, Revision]:
        data, revision = self._read_revision("experiment", experiment_id, number)
        # Validated at insertion. A reference-planning experiment may have no assigned device.
        return experiment_from_dict(data, allow_unassigned=True), revision
