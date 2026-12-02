"""Read-only views over a lab's memory graph: overview, node detail, outcomes and the steward queue."""

from __future__ import annotations

import json
import sqlite3

from .memory import PROMOTABLE, current_calibration, get_node, is_shared_lab, node_id, stewards
from .store import NotFound, Store

_STATUS = "COALESCE((SELECT decision FROM memory_reviews WHERE node_id=n.id ORDER BY id DESC LIMIT 1), 'observed')"
_NEWEST = "ORDER BY n.created_at DESC, n.rowid DESC"
QUEUE_LIMIT = 100
EDGE_LIMIT = 200


def _nodes(db: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [get_node(db, row[0]) for row in db.execute(sql, params)]


def _linked_runs(db: sqlite3.Connection, node: str, edge: str) -> list[sqlite3.Row]:
    return db.execute("SELECT n.id, n.body FROM memory_nodes n JOIN memory_edges e ON e.src=n.id AND e.kind=? "
                      f"WHERE e.dst=? AND n.kind='run' {_NEWEST}", (edge, node)).fetchall()


def _split(runs: list[sqlite3.Row]) -> tuple[int, int]:
    # Imported runs carry no outcome; they count as runs but neither estimated nor withheld.
    found = [json.loads(r["body"]).get("outcome") for r in runs]
    return found.count("estimated"), found.count("withheld")


def outcomes(db: sqlite3.Connection, node: dict) -> dict:
    edge = {"instrument": "uses_instrument", "protocol": "ran", "application": "ran"}.get(node["kind"])
    runs = _linked_runs(db, node["id"], edge) if edge else []
    estimated, withheld = _split(runs)
    failures = _nodes(db, "SELECT n.id FROM memory_nodes n JOIN memory_edges e ON e.src=n.id AND e.kind='about' "
                          f"WHERE e.dst=? AND n.kind='note' AND json_extract(n.body, '$.note_type')='failure' {_NEWEST}",
                      (node["id"],))
    return {"runs": len(runs), "estimated": estimated, "withheld": withheld,
            "recent": [get_node(db, r["id"]) for r in runs[:5]], "failures": failures}


def _notes(db: sqlite3.Connection, instrument: str, state: str) -> int:
    return db.execute("SELECT COUNT(*) FROM memory_nodes n JOIN memory_edges e ON e.src=n.id AND e.kind='about' "
                      f"WHERE e.dst=? AND n.kind='note' AND {_STATUS}=?", (instrument, state)).fetchone()[0]


def overview(store: Store, lab_id: str) -> dict:
    lab, _ = store.get_lab(lab_id)
    with store.read_transaction() as db:
        counts: dict[str, dict[str, int]] = {}
        for row in db.execute(f"SELECT n.kind, {_STATUS} AS state, COUNT(*) AS c FROM memory_nodes n "
                              "WHERE n.lab_id=? GROUP BY n.kind, state", (lab_id,)):
            counts.setdefault(row["kind"], {})[row["state"]] = row["c"]
        instruments = []
        for instrument in lab.instruments:
            candidate = node_id(lab_id, "instrument", "lab", instrument.id)
            exists = db.execute("SELECT 1 FROM memory_nodes WHERE id=?", (candidate,)).fetchone() is not None
            runs = _linked_runs(db, candidate, "uses_instrument") if exists else []
            estimated, withheld = _split(runs)
            instruments.append({
                "id": instrument.id, "name": instrument.name, "model": instrument.model,
                "node_id": candidate if exists else None,
                "current_calibration": current_calibration(db, lab_id, instrument.id),
                "runs": len(runs), "estimated": estimated, "withheld": withheld,
                "verified_notes": _notes(db, candidate, "verified") if exists else 0,
                "observed_notes": _notes(db, candidate, "observed") if exists else 0})
        conventions = _nodes(db, f"SELECT n.id FROM memory_nodes n WHERE n.lab_id=? AND n.kind='convention' "
                                 f"AND {_STATUS}='verified' ORDER BY n.created_at, n.rowid", (lab_id,))
        return {"lab_id": lab_id, "lab_name": lab.name, "shared": is_shared_lab(store, lab_id),
                "stewards": stewards(db, lab_id), "counts": counts, "instruments": instruments,
                "conventions": conventions}


_WALK = """
WITH RECURSIVE walk(node, via, kind, direction, depth) AS (
    SELECT ?, NULL, NULL, NULL, 0
    UNION
    SELECT CASE WHEN e.src=w.node THEN e.dst ELSE e.src END, w.node, e.kind,
           CASE WHEN e.src=w.node THEN 'out' ELSE 'in' END, w.depth + 1
    FROM walk w JOIN memory_edges e ON e.src=w.node OR e.dst=w.node WHERE w.depth < ?
)
SELECT node, via, kind, direction, MIN(depth) AS depth FROM walk WHERE depth > 0 AND node != ?
GROUP BY node ORDER BY depth, kind, direction, node LIMIT ?
"""


def node_detail(store: Store, node: str, depth: int = 1) -> dict:
    depth = max(1, min(3, int(depth)))
    with store.read_transaction() as db:
        root = get_node(db, node)
        # UNION drops repeated (node, edge) steps, so cycles and shared neighbours do not multiply rows.
        rows = db.execute(_WALK, (node, depth, node, EDGE_LIMIT + 1)).fetchall()
        edges = [{"kind": row["kind"], "direction": row["direction"], "node": get_node(db, row["node"]),
                  "via": row["via"], "depth": row["depth"]} for row in rows[:EDGE_LIMIT]]
        result = {"node": root, "edges": edges, "truncated": len(rows) > EDGE_LIMIT}
        if root["kind"] in ("instrument", "protocol", "application"):
            result["outcomes"] = outcomes(db, root)
        if root["kind"] == "protocol":
            result["provenance"] = provenance(db, root["ref"])
        return result


def provenance(db: sqlite3.Connection, resource_id: str | None) -> str | None:
    """How a released procedure was grounded: 'sourced', 'reviewer_signed', or None if not recorded."""
    row = db.execute("SELECT provenance FROM memory_release_provenance WHERE resource_id=? "
                     "ORDER BY submission DESC LIMIT 1", (resource_id,)).fetchone()
    return row[0] if row else None


def queue(store: Store, lab_id: str) -> dict:
    """List the newest observed, verified and pending reuse items, at most QUEUE_LIMIT of each."""
    from . import memory_reuse
    store.get_lab(lab_id)
    marks = ",".join("?" * len(PROMOTABLE))
    with store.read_transaction() as db:
        observed, verified = (_nodes(db, f"SELECT n.id FROM memory_nodes n WHERE n.lab_id=? AND n.kind IN ({marks}) "
                                         f"AND {_STATUS}=? {_NEWEST} LIMIT ?", (lab_id, *PROMOTABLE, state, QUEUE_LIMIT))
                              for state in ("observed", "verified"))
        reuse, labs, roots = [], {}, {}

        def root(project):
            if project not in roots:
                try:
                    roots[project] = store.get_experiment(project)[0]
                except NotFound:
                    roots[project] = None
            return roots[project]
        for row in db.execute("SELECT resource_id, target_project, requested_by FROM memory_reuse_requests "
                              "ORDER BY at DESC, rowid DESC").fetchall():
            target = root(row["target_project"])
            if target is None or target.lab_id != lab_id:
                continue
            warnings = memory_reuse.warnings_for(store, row["resource_id"], labs)
            if memory_reuse.reuse_state(db, row["resource_id"], row["target_project"], warnings) != "needs_decision":
                continue
            resource = memory_reuse.resource_summary(db, row["resource_id"])
            origin = root(resource["project_id"]) if resource["project_id"] else None
            reuse.append({"resource_id": row["resource_id"], "resource_title": resource["title"],
                          "origin_project": resource["project_id"], "origin_project_title": origin and origin.title,
                          "target_project": row["target_project"], "target_project_title": target.title,
                          "requested_by": row["requested_by"], "warnings": warnings})
            if len(reuse) == QUEUE_LIMIT:
                break
        return {"observed": observed, "verified": verified, "reuse": reuse}
