"""Warn about, and let a lab steward decide on, reusing work from another project in the same lab."""

from __future__ import annotations

import datetime
import re
import sqlite3

from . import experiment_catalog
from .context import ContextError, canonical_digest, to_dict
from .memory import LabMemoryError, current_calibration, get_node, is_shared_lab, node_id, require_steward, status
from .memory_capture import resource_node
from .store import NotFound, Store

_CITED = re.compile(r"memory:(mem-[0-9a-f]{24})")
MESSAGE = "A lab steward must decide whether this work from another project can be reused here."
_NO_BASIS = {"code": "no_release_basis",
             "detail": "Released before lab memory recorded which instruments and calibration it relied on."}


def _resource(db: sqlite3.Connection, resource_id: str):
    return db.execute("SELECT id, lab_id, project_id FROM memory_nodes WHERE ref=? AND kind IN ('protocol','application') "
                      "AND source_kind IN ('work_order','drift_request') ORDER BY created_at DESC, rowid DESC LIMIT 1",
                      (resource_id,)).fetchone()


def _maintenance(db: sqlite3.Connection, lab_id: str, instrument_id: str, since: str) -> list[dict]:
    # Timestamps have second resolution: an event in the same second as the release is treated as after it.
    rows = db.execute("SELECT n.id FROM memory_nodes n JOIN memory_edges e ON e.src=n.id AND e.kind='about' "
                      "WHERE e.dst=? AND n.kind='maintenance' AND n.lab_id=? AND n.created_at>=? "
                      "ORDER BY n.created_at, n.id", (node_id(lab_id, "instrument", "lab", instrument_id), lab_id, since))
    return [node for row in rows if (node := get_node(db, row[0]))["status"] != "dismissed"]


def warnings_for(store: Store, resource_id: str) -> list[dict]:
    db = store.connection
    resource = _resource(db, resource_id)
    if resource is None:
        return [dict(_NO_BASIS)]
    lab_id = resource["lab_id"]
    try:
        lab, _ = store.get_lab(lab_id)
    except NotFound:
        lab = None
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    warnings = []
    bases = db.execute("SELECT instrument_id, instrument_digest, calibration_node, recorded_at "
                       "FROM memory_release_basis WHERE resource_id=?", (resource_id,)).fetchall()
    if not bases:
        warnings.append(dict(_NO_BASIS))
    for basis in bases:
        key = basis["instrument_id"]
        instrument = lab.instrument(key) if lab is not None else None
        if instrument is None:
            warnings.append({"code": "instrument_changed", "instrument_id": key,
                             "detail": f"Instrument {key} was removed from the lab since release."})
        elif canonical_digest(to_dict(instrument)) != basis["instrument_digest"]:
            warnings.append({"code": "instrument_changed", "instrument_id": key,
                             "detail": f"Instrument {key} changed since release (firmware, limits or commands)."})
        for event in _maintenance(db, lab_id, key, basis["recorded_at"]):
            warnings.append({"code": "maintenance", "instrument_id": key,
                             "detail": f"{event['body']['event'].capitalize()} recorded on {key} since release "
                                       f"({event['id']}): {event['body']['text']}"})
        current = current_calibration(db, lab_id, key)
        if current != basis["calibration_node"]:
            warnings.append({"code": "calibration_changed", "instrument_id": key,
                             "detail": f"The current verified calibration of {key} ({current or 'none'}) differs "
                                       f"from the one used at release ({basis['calibration_node'] or 'none'})."})
        standard = get_node(db, current)["body"].get("standard") if current else None
        if standard and standard["expires"] < today:
            warnings.append({"code": "lot_expired", "instrument_id": key,
                             "detail": f"Standard {standard['name']} lot {standard['lot']} in the current "
                                       f"calibration of {key} expired on {standard['expires']}."})
    released = db.execute("SELECT s.artifact FROM work_orders o JOIN submissions s ON s.work_order_id=o.id "
                          "AND s.number=o.released_submission WHERE o.id=?", (resource_id,)).fetchone()
    for note in sorted(set(_CITED.findall(released[0]))) if released else ():
        if status(db, note) == "retired":
            warnings.append({"code": "retired_note", "detail": f"Cites retired lab note memory:{note}."})
    return sorted(warnings, key=lambda w: (w["code"], w.get("instrument_id", "")))


def warnings_digest(warnings: list[dict]) -> str:
    return canonical_digest(warnings)


def reuse_state(db: sqlite3.Connection, resource_id: str, target_project: str, warnings: list[dict]) -> str:
    if not warnings:
        return "allowed"
    latest = db.execute("SELECT decision, warnings_digest FROM memory_reuse_decisions WHERE resource_id=? "
                        "AND target_project=? ORDER BY id DESC LIMIT 1", (resource_id, target_project)).fetchone()
    if latest is None:
        return "needs_decision"
    if latest["decision"] == "deny":
        return "denied"
    return "allowed" if latest["warnings_digest"] == warnings_digest(warnings) else "needs_decision"


def decide_reuse(store: Store, resource_id: str, target_project: str, actor: str, decision: str, note: str) -> dict:
    from . import research_experiments
    if decision not in ("allow", "deny"):
        raise ContextError("decision must be allow or deny")
    if not isinstance(note, str) or not note.strip():
        raise ContextError("a note is required")
    with store.transaction() as db:
        root, _ = research_experiments.check_project(store, target_project)
        if not isinstance(resource_id, str):
            raise ContextError("resource_id must be a work order or analysis request id")
        # Work released before lab memory has no node yet; create it from the resource's project.
        resource = get_node(db, resource_node(store, resource_id))
        if is_shared_lab(store, root.lab_id):
            raise LabMemoryError("Projects in a shared lab do not reuse work across projects.")
        if resource["lab_id"] != root.lab_id:
            raise LabMemoryError(f"{resource_id} belongs to another lab than project {target_project}")
        require_steward(db, root.lab_id, actor)
        warnings = warnings_for(store, resource_id)
        digest = warnings_digest(warnings)
        db.execute("INSERT INTO memory_reuse_decisions (resource_id, target_project, decision, warnings_digest, actor, "
                   "note) VALUES (?, ?, ?, ?, ?, ?)", (resource_id, target_project, decision, digest, actor, note))
        return {"resource_id": resource_id, "target_project": target_project, "decision": decision, "actor": actor,
                "note": note, "warnings": warnings, "warnings_digest": digest,
                "reuse": reuse_state(db, resource_id, target_project, warnings)}


def _lab_projects(store: Store, lab_id: str) -> list[str]:
    # The same registered-project rule as investigations.projects, limited to one lab.
    children = {row[0] for row in store.connection.execute(
        "SELECT context_id FROM research_investigations WHERE context_id IS NOT NULL")}
    return [row["id"] for row in experiment_catalog.summary_rows(store) if row["lab_id"] == lab_id
            and not experiment_catalog.is_generated(row["id"], lab_id) and row["id"] not in children]


def cross_project_candidates(store: Store, project: str) -> list[dict]:
    from .investigations import resources
    lab_id = store.get_experiment(project)[0].lab_id
    if is_shared_lab(store, lab_id):
        return []
    result = []
    for origin in _lab_projects(store, lab_id):
        if origin == project:
            continue
        for item in resources(store, origin):
            if not ((item["kind"] == "procedure" and item["status"] == "released")
                    or (item["kind"] == "app" and item["status"] in ("ready", "released"))):
                continue
            warnings = warnings_for(store, item["id"])
            state = reuse_state(store.connection, item["id"], project, warnings)
            if state != "denied":
                result.append({**item, "origin_project": origin, "warnings": warnings, "reuse": state})
    return result


def option_label(store: Store, item: dict) -> str:
    label = item["title"] + " · " + item["id"]
    if "origin_project" not in item:
        return label
    label += " · from " + store.get_experiment(item["origin_project"])[0].title
    if warnings := item["warnings"]:
        count = len(warnings)
        codes = ", ".join(dict.fromkeys(w["code"] for w in warnings))
        label += f" · {count} warning{'s' if count != 1 else ''}: {codes}"
    return label


def request_decision(db: sqlite3.Connection, resource_id: str, target_project: str, actor: str) -> None:
    db.execute("INSERT OR IGNORE INTO memory_reuse_requests (resource_id, target_project, requested_by) "
               "VALUES (?, ?, ?)", (resource_id, target_project, actor))
