"""Record releases, corrections, supersession and ready apps in the lab memory graph."""

from __future__ import annotations

import json
import sqlite3

from . import analysis_requests, experiment_catalog
from .context import ContextError, canonical_digest, to_dict
from .memory import LabMemoryError, add_node, current_calibration, instrument_node, link
from .store import NotFound, Store, TransactionLost
from .workorders import WorkOrder, WorkOrders


def project_for_experiment(db: sqlite3.Connection, experiment_id: str | None) -> str | None:
    if not isinstance(experiment_id, str) or not experiment_id:
        return None
    parent = db.execute("SELECT project_id FROM research_investigations WHERE context_id=?",
                        (experiment_id,)).fetchone()
    if parent:
        return parent[0]
    row = db.execute("SELECT json_extract(body,'$.lab_id') FROM records WHERE kind='experiment' AND id=? "
                     "ORDER BY number DESC LIMIT 1", (experiment_id,)).fetchone()
    if row is None or experiment_catalog.is_generated(experiment_id, row[0]):
        return None
    return experiment_id


def project_for_order(store: Store, order: WorkOrder) -> str | None:
    db = store.connection
    candidates = []
    intake = db.execute("SELECT json_extract(profile,'$.project.id'), "
                        "json_extract(profile,'$.research_context.experiment.id') "
                        "FROM tabular_intakes WHERE work_order_id=?", (order.id,)).fetchone()
    if intake:
        candidates.extend(intake)
    attached = db.execute("SELECT project_id FROM research_app_projects WHERE app_id=?", (order.id,)).fetchone()
    if attached:
        candidates.append(attached[0])
    candidates.append(order.experiment_id)
    for candidate in candidates:
        if project := project_for_experiment(db, candidate):
            return project
    return None


def memory_lab(store: Store, project: str | None, fallback_lab: str) -> str:
    if project is None:
        return fallback_lab
    try:
        return store.get_experiment(project)[0].lab_id
    except NotFound:
        return fallback_lab


def _drift(store: Store, resource_id: str):
    row = store.connection.execute("SELECT objective, contexts FROM drift_requests WHERE id=?",
                                   (resource_id,)).fetchone()
    if row is None:
        raise NotFound("Unknown analysis request.")
    contexts = json.loads(row["contexts"])
    attached = store.connection.execute("SELECT project_id FROM research_app_projects WHERE app_id=?",
                                        (resource_id,)).fetchone()
    project = project_for_experiment(store.connection, attached[0] if attached else (
        contexts[0].get("experiment", {}).get("id") if len(contexts) == 1 else None))
    pinned = next((c["lab"]["id"] for c in contexts if c.get("lab", {}).get("id")), None)
    return row["objective"], contexts, project, memory_lab(store, project, pinned or "") or None


def _resource(store: Store, resource_id: str, *, kind, title, resource_kind, source_kind, lab, project) -> str:
    return add_node(store.connection, lab_id=lab, kind=kind, body={"title": title, "resource_kind": resource_kind},
                    actor="system", source_kind=source_kind, source_ref=resource_id, ref=resource_id,
                    project_id=project)


def _order_node(store: Store, order: WorkOrder) -> tuple[str, str, str | None]:
    project = project_for_order(store, order)
    lab = memory_lab(store, project, order.lab_id)
    kind = "application" if order.kind == "analysis_app" else "protocol"
    node = _resource(store, order.id, kind=kind, title=order.objective, resource_kind=order.kind,
                     source_kind="work_order", lab=lab, project=project)
    return node, lab, project


def _drift_node(store: Store, resource_id: str):
    title, contexts, project, lab = _drift(store, resource_id)
    if lab is None:
        return None, lab, project, contexts
    node = _resource(store, resource_id, kind="application", title=title,
                     resource_kind=analysis_requests.kind(resource_id), source_kind="drift_request",
                     lab=lab, project=project)
    return node, lab, project, contexts


def resource_node(store: Store, resource_id: str) -> str:
    if resource_id.startswith(analysis_requests.PREFIXES):
        node = _drift_node(store, resource_id)[0]
        if node is None:
            raise LabMemoryError(f"{resource_id} names no lab, so lab memory cannot record it")
        return node
    return _order_node(store, WorkOrders(store).get(resource_id))[0]


def _lab_instruments(store: Store, lab_id: str, lab_revision: int | None) -> list[tuple[str, dict]]:
    try:
        lab, _ = store.get_lab(lab_id, lab_revision)
    except (NotFound, ContextError):
        return []
    return [(instrument.id, to_dict(instrument)) for instrument in lab.instruments]


def _instruments(store: Store, lab_id: str, lab_revision: int | None, experiment_id: str | None,
                 experiment_revision: int | None = None) -> list[tuple[str, dict]]:
    """The instruments an experiment names, or every lab instrument when it names none (which over-warns)."""
    if experiment_id is None:
        return []
    try:
        experiment, _ = store.get_experiment(experiment_id, experiment_revision)
        lab, _ = store.get_lab(lab_id, lab_revision)
    except (NotFound, ContextError):
        return []
    if not experiment.instrument_ids:
        return [(instrument.id, to_dict(instrument)) for instrument in lab.instruments]
    return [(key, to_dict(instrument)) for key in experiment.instrument_ids
            if (instrument := lab.instrument(key)) is not None]


def _order_instruments(store: Store, order: WorkOrder) -> tuple[str, str, str | None, list[tuple[str, dict]]]:
    """Return the order's resource node, memory lab, project and the instruments it relied on."""
    node, lab_id, project = _order_node(store, order)
    if lab_id == order.lab_id:
        instruments = _instruments(store, lab_id, order.lab_revision, order.experiment_id, order.experiment_revision)
    else:
        instruments = _instruments(store, lab_id, None, project)
    return node, lab_id, project, instruments


def _record_basis(store: Store, node: str, lab_id: str, resource_id: str, submission: int | None,
                  instruments, as_of: str | None = None) -> None:
    """Record what a release relied on, as it was then: ``as_of`` is the release time when replaying history."""
    db = store.connection
    for instrument_id, data in instruments:
        link(db, node, instrument_node(db, lab_id, instrument_id), "uses_instrument")
        db.execute("INSERT INTO memory_release_basis (resource_id, submission, instrument_id, instrument_digest, "
                   "calibration_node, recorded_at) VALUES (?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP)) "
                   "ON CONFLICT DO NOTHING",
                   (resource_id, submission, instrument_id, canonical_digest(data),
                    current_calibration(db, lab_id, instrument_id, as_of), as_of))


def on_release(store: Store, order: WorkOrder, submission: int, as_of: str | None = None) -> None:
    node, lab_id, _, instruments = _order_instruments(store, order)
    _record_basis(store, node, lab_id, order.id, submission, instruments, as_of)
    if order.kind != "procedure":
        return  # only procedures are drafted from sources or signed off step by step
    # Derived from the stored sign-offs, so a backfill records the same provenance.
    signed = store.connection.execute("SELECT 1 FROM step_signoffs WHERE work_order_id=? AND submission=? LIMIT 1",
                                      (order.id, submission)).fetchone()
    store.connection.execute("INSERT INTO memory_release_provenance (resource_id, submission, provenance) "
                             "VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                             (order.id, submission, "reviewer_signed" if signed else "sourced"))


def on_rejection(store: Store, order: WorkOrder, submission: int, person: str, reason: str) -> None:
    target, lab_id, project, instruments = _order_instruments(store, order)
    db = store.connection
    note = add_node(db, lab_id=lab_id, kind="note", body={"text": reason, "note_type": "correction"},
                    actor=person, source_kind="rejection", source_ref=f"{order.id}#{submission}", project_id=project)
    link(db, note, target, "about")
    for instrument_id, _ in instruments:
        link(db, note, instrument_node(db, lab_id, instrument_id), "about")


def on_supersede(store: Store, previous_order: str | None, new_order: str) -> None:
    if previous_order is None:
        return
    link(store.connection, resource_node(store, new_order), resource_node(store, previous_order), "supersedes")


def on_app_ready(store: Store, request_id: str, as_of: str | None = None) -> None:
    node, lab_id, project, contexts = _drift_node(store, request_id)
    if node is None:
        return
    instruments, seen = [], set()
    for context in contexts:
        lab = context.get("lab", {})
        if lab.get("id") == lab_id:
            revision = lab.get("revision") if type(lab.get("revision")) is int else None
            found = ([(i["id"], i) for i in lab.get("instruments", ())]
                     or _lab_instruments(store, lab_id, revision))
        else:
            found = _instruments(store, lab_id, None, project)
        for instrument_id, data in found:
            if instrument_id not in seen:
                seen.add(instrument_id)
                instruments.append((instrument_id, data))
    _record_basis(store, node, lab_id, request_id, None, instruments, as_of)


def _outcome(source_kind: str, receipt: dict) -> tuple[str, str, dict, str]:
    if source_kind == "tabular_run":
        return receipt["status"], receipt["unit"], receipt["results"], receipt["csv_digest"]
    key, unit, extra = (("concentration_mg_l", "mg/L", "mean_absorbance_au") if source_kind == "b12_result"
                        else ("moisture_pct", receipt.get("unit", ""), "mean_refractive_index"))
    value = {key: receipt[key], extra: receipt[extra], "reason": receipt["reason"]}
    return ("estimated" if receipt[key] is not None else "withheld"), unit, value, receipt["readings_digest"]


def _b12_calibration(db: sqlite3.Connection, lab_id: str, project: str | None) -> str:
    from .b12_analysis import CALIBRATION
    from .b12_service import _SIM_EXPERIMENT
    return add_node(db, lab_id=lab_id, kind="calibration", body={**CALIBRATION, "instrument_id": _SIM_EXPERIMENT.instrument_ids[0]},
                    actor="system", source_kind="builtin", source_ref=CALIBRATION["id"], project_id=project)


def on_run(store: Store, source_kind: str, run_ref: str, receipt: dict, as_of: str | None = None) -> str:
    if source_kind not in ("b12_result", "tabular_run", "honey_run"):
        raise ContextError(f"unknown run source {source_kind}")
    db = store.connection
    order_id = receipt["work_order_id"]
    resource, lab_id, project, fallback = _order_instruments(store, WorkOrders(store).get(order_id))
    outcome, unit, results, digest = _outcome(source_kind, receipt)
    body = {"outcome": outcome, "unit": unit, "results": results, "work_order_id": order_id,
            "submission": receipt["submission"], "actor": receipt["actor"], "approved_by": receipt["approved_by"],
            "data_digest": digest}
    run = add_node(db, lab_id=lab_id, kind="run", body=body, actor=receipt["actor"], source_kind=source_kind,
                   source_ref=run_ref, ref=run_ref, project_id=project)
    link(db, run, resource, "ran")
    basis = [row[0] for row in db.execute("SELECT instrument_id FROM memory_release_basis WHERE resource_id=? "
                                          "ORDER BY instrument_id", (order_id,))]
    for instrument_id in basis or [key for key, _ in fallback]:
        link(db, run, instrument_node(db, lab_id, instrument_id), "uses_instrument")
        if source_kind != "b12_result" and (calibration := current_calibration(db, lab_id, instrument_id, as_of)):
            link(db, run, calibration, "calibrated_with")
    if source_kind == "b12_result":
        link(db, run, _b12_calibration(db, lab_id, project), "calibrated_with")
    return run


def _replay(store: Store, counts: dict, key: str, replay) -> None:
    try:
        with store.savepoint("backfill_row"):
            replay()
    except TransactionLost:
        raise  # Earlier rows are gone too; stop rather than report them as replayed.
    except Exception:
        # Any row that cannot be replayed is skipped, so an old database still opens.
        counts["skipped"] += 1
    else:
        counts[key] += 1


def backfill(store: Store) -> dict:
    """Replay history into memory. Each release and run is recorded as of when it happened, so calibrations
    and maintenance entered before the backfill still count as changes since then."""
    db, orders = store.connection, WorkOrders(store)
    counts = dict.fromkeys(("releases", "rejections", "supersessions", "apps", "runs", "skipped"), 0)
    for row in db.execute("SELECT o.id, o.released_submission, (SELECT MAX(e.at) FROM events e WHERE "
                          "e.work_order_id=o.id AND e.event='approved' AND e.submission=o.released_submission) AS at "
                          "FROM work_orders o WHERE o.released_submission IS NOT NULL ORDER BY o.rowid").fetchall():
        _replay(store, counts, "releases",
                lambda: on_release(store, orders.get(row["id"]), row["released_submission"], row["at"]))
    for row in db.execute("SELECT work_order_id, submission, actor, note FROM events WHERE event='rejected' "
                          "AND submission IS NOT NULL ORDER BY rowid").fetchall():
        _replay(store, counts, "rejections", lambda: on_rejection(
            store, orders.get(row["work_order_id"]), row["submission"], row["actor"], row["note"]))
    for row in db.execute("SELECT work_order_id, previous_order FROM procedure_drafts "
                          "WHERE previous_order IS NOT NULL").fetchall():
        _replay(store, counts, "supersessions", lambda: on_supersede(store, row["previous_order"], row["work_order_id"]))
    for row in db.execute("SELECT r.id, (SELECT MAX(t.created_at) FROM drift_turns t WHERE t.request_id=r.id) AS at "
                          "FROM drift_requests r WHERE r.status='ready'").fetchall():
        _replay(store, counts, "apps", lambda: on_app_ready(store, row["id"], row["at"]))
    for kind, table, ref in (("b12_result", "b12_results", "reading_id"), ("tabular_run", "tabular_runs", "id"),
                             ("honey_run", "honey_runs", "id")):
        for row in db.execute(f"SELECT {ref} AS ref, receipt, created_at FROM {table} ORDER BY {ref}").fetchall():
            _replay(store, counts, "runs", lambda: on_run(
                store, kind, str(row["ref"]), json.loads(row["receipt"]), row["created_at"]))
    return counts
