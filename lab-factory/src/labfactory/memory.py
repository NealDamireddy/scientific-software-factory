from __future__ import annotations

import json
import re
import sqlite3

from .context import canonical_digest
from .store import NotFound, Store
from .workorders import WorkOrderError


class LabMemoryError(WorkOrderError):
    """Invalid lab memory request."""


class NotSteward(LabMemoryError):
    """The person is not a steward of this lab."""


NODE_KINDS = ("instrument", "protocol", "application", "run", "calibration", "note", "maintenance",
              "convention", "person")
EDGE_KINDS = ("uses_instrument", "ran", "calibrated_with", "calibrates", "about", "supersedes",
              "derived_from", "performed_by", "in_project")
NOTE_TYPES = ("correction", "deviation", "failure", "general")
PROMOTABLE = ("note", "convention", "calibration", "maintenance", "run")
UNVERIFIED_LABEL = "Not verified by a lab steward"
_REFERENCE_LAB = re.compile(r"reference-lab-[0-9a-f]{64}")


def node_id(lab_id: str, kind: str, source_kind: str, source_ref: str) -> str:
    return "mem-" + canonical_digest([lab_id, kind, source_kind, source_ref])[:24]


def add_node(db: sqlite3.Connection, *, lab_id: str, kind: str, body: dict, actor: str,
             source_kind: str, source_ref: str, ref: str | None = None,
             project_id: str | None = None, source_digest: str | None = None) -> str:
    if kind not in NODE_KINDS:
        raise LabMemoryError(f"unknown memory node kind {kind}")
    identifier = node_id(lab_id, kind, source_kind, source_ref)
    db.execute(
        "INSERT INTO memory_nodes (id, lab_id, kind, ref, project_id, source_kind, source_ref, "
        "source_digest, body, actor) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
        (identifier, lab_id, kind, ref, project_id, source_kind, source_ref, source_digest,
         json.dumps(body, sort_keys=True), actor),
    )
    return identifier


def link(db: sqlite3.Connection, src: str, dst: str, kind: str, ref: str = "") -> None:
    db.execute("INSERT INTO memory_edges (src, dst, kind, ref) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
               (src, dst, kind, ref))


def status(db: sqlite3.Connection, node: str) -> str:
    row = db.execute("SELECT decision FROM memory_reviews WHERE node_id=? ORDER BY id DESC LIMIT 1",
                     (node,)).fetchone()
    return row[0] if row else "observed"


def get_node(db: sqlite3.Connection, node: str) -> dict:
    row = db.execute("SELECT * FROM memory_nodes WHERE id=?", (node,)).fetchone()
    if row is None:
        raise NotFound(f"unknown memory node {node}")
    current = status(db, node)
    result = {
        "id": row["id"], "lab_id": row["lab_id"], "kind": row["kind"], "ref": row["ref"],
        "project_id": row["project_id"],
        "source": {"kind": row["source_kind"], "ref": row["source_ref"], "digest": row["source_digest"]},
        "body": json.loads(row["body"]), "actor": row["actor"], "created_at": row["created_at"],
        "status": current, "verified": current == "verified",
    }
    if not result["verified"]:
        result["label"] = UNVERIFIED_LABEL
    return result


def instrument_node(db: sqlite3.Connection, lab_id: str, instrument_id: str) -> str:
    return add_node(db, lab_id=lab_id, kind="instrument", body={"instrument_id": instrument_id},
                    actor="system", source_kind="lab", source_ref=instrument_id, ref=instrument_id)


def is_shared_lab(store: Store, lab_id: str) -> bool:
    from . import b12_service, honey_service, tabular_service
    from .investigations import _WORKSPACE_LAB
    if lab_id in (_WORKSPACE_LAB.id, tabular_service.LAB.id) or _REFERENCE_LAB.fullmatch(lab_id):
        return True
    for experiment_id in (b12_service.EXPERIMENT_ID, honey_service.EXPERIMENT_ID):
        try:
            experiment, _ = store.get_experiment(experiment_id)
        except NotFound:
            continue
        if experiment.lab_id == lab_id:
            return True
    return False


def stewards(db: sqlite3.Connection, lab_id: str) -> list[str]:
    return [row[0] for row in db.execute(
        "SELECT person FROM memory_stewards WHERE lab_id=? ORDER BY at, person", (lab_id,))]


def require_steward(db: sqlite3.Connection, lab_id: str, person: str) -> None:
    if person not in stewards(db, lab_id):
        raise NotSteward(f"{person} is not a steward of lab {lab_id}")


def add_steward(store: Store, lab_id: str, person: str, actor: str) -> dict:
    if not person.strip() or not actor.strip():
        raise LabMemoryError("steward and actor are required")
    store.get_lab(lab_id)
    with store.transaction() as db:
        current = stewards(db, lab_id)
        if current and actor not in current:
            raise NotSteward(f"{actor} is not a steward of lab {lab_id}")
        db.execute("INSERT OR IGNORE INTO memory_stewards (lab_id, person, added_by) VALUES (?, ?, ?)",
                   (lab_id, person, actor))
        return {"lab_id": lab_id, "stewards": stewards(db, lab_id)}
