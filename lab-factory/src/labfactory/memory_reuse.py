"""Warn about, and let a lab steward decide on, reusing work from another project in the same lab."""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from dataclasses import replace
from pathlib import Path

from . import experiment_catalog
from .context import ContextError, canonical_digest, to_dict
from .memory import (LabMemoryError, current_calibration, get_node, is_shared_lab, node_id, person_name,
                     require_steward, status)
from .memory_capture import resource_node
from .store import NotFound, Store

_CITED = re.compile(r"memory:(mem-[0-9a-f]{24})")
MESSAGE = "A lab steward must decide whether this work from another project can be reused here."
_NO_BASIS = {"code": "no_release_basis",
             "detail": "Released before lab memory recorded which instruments and calibration it relied on."}
_NO_INSTRUMENTS = {"code": "no_instruments",
                   "detail": "This lab lists no instruments, so lab memory cannot tell whether anything changed."}


def _resource(db: sqlite3.Connection, resource_id: str):
    return db.execute("SELECT id, lab_id, project_id, body FROM memory_nodes WHERE ref=? AND kind IN ('protocol','application') "
                      "AND source_kind IN ('work_order','drift_request') ORDER BY created_at DESC, rowid DESC LIMIT 1",
                      (resource_id,)).fetchone()


def resource_summary(db: sqlite3.Connection, resource_id: str) -> dict:
    """The title and origin project lab memory recorded for a released resource."""
    row = _resource(db, resource_id)
    if row is None:
        order = db.execute("SELECT objective FROM work_orders WHERE id=? UNION ALL "
                           "SELECT objective FROM drift_requests WHERE id=?", (resource_id, resource_id)).fetchone()
        return {"title": order[0] if order else resource_id, "project_id": None}
    return {"title": json.loads(row["body"]).get("title") or resource_id, "project_id": row["project_id"]}


def _maintenance(db: sqlite3.Connection, lab_id: str, instrument_id: str, since: str) -> list[dict]:
    # Timestamps have second resolution: an event in the same second as the release is treated as after it.
    rows = db.execute("SELECT n.id FROM memory_nodes n JOIN memory_edges e ON e.src=n.id AND e.kind='about' "
                      "WHERE e.dst=? AND n.kind='maintenance' AND n.lab_id=? AND n.created_at>=? "
                      "ORDER BY n.created_at, n.id", (node_id(lab_id, "instrument", "lab", instrument_id), lab_id, since))
    return [node for row in rows if (node := get_node(db, row[0]))["status"] != "dismissed"]


def _lab(store: Store, lab_id: str, labs: dict):
    if lab_id not in labs:
        try:
            labs[lab_id] = store.get_lab(lab_id)[0]
        except NotFound:
            labs[lab_id] = None
    return labs[lab_id]


def warnings_for(store: Store, resource_id: str, labs: dict | None = None) -> list[dict]:
    """List what changed since a release. Pass the same ``labs`` dict across calls to load each lab once."""
    db = store.connection
    resource = _resource(db, resource_id)
    if resource is None:
        return [dict(_NO_BASIS)]
    lab_id = resource["lab_id"]
    lab = _lab(store, lab_id, {} if labs is None else labs)
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    warnings = []
    bases = db.execute("SELECT instrument_id, instrument_digest, calibration_node, recorded_at "
                       "FROM memory_release_basis WHERE resource_id=?", (resource_id,)).fetchall()
    if not bases:
        warnings.append(dict(_NO_INSTRUMENTS if lab is not None and not lab.instruments else _NO_BASIS))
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
    actor = person_name(actor)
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


def _lab_projects(store: Store, lab_id: str) -> list[tuple[str, str]]:
    # The same registered-project rule as investigations.projects, limited to one lab.
    children = {row[0] for row in store.connection.execute(
        "SELECT context_id FROM research_investigations WHERE context_id IS NOT NULL")}
    return [(row["id"], row["title"]) for row in experiment_catalog.summary_rows(store) if row["lab_id"] == lab_id
            and not experiment_catalog.is_generated(row["id"], lab_id) and row["id"] not in children]


def foreign_resources(store: Store, project: str) -> list[dict]:
    """Released work from the lab's other projects, without warnings yet. Work a steward denied is left out."""
    from .investigations import resources
    db = store.connection
    lab_id = store.get_experiment(project)[0].lab_id
    if is_shared_lab(store, lab_id):
        return []
    # A denial stands only while warnings remain, so only denied work needs its warnings now.
    denied = {row[0] for row in db.execute(
        "SELECT resource_id FROM memory_reuse_decisions d WHERE target_project=? AND decision='deny' AND id=("
        "SELECT MAX(id) FROM memory_reuse_decisions WHERE resource_id=d.resource_id AND target_project=?)",
        (project, project))}
    labs, result = {}, []
    for origin, title in _lab_projects(store, lab_id):
        if origin == project:
            continue
        for item in resources(store, origin):
            if not ((item["kind"] == "procedure" and item["status"] == "released")
                    or (item["kind"] == "app" and item["status"] in ("ready", "released"))):
                continue
            if item["id"] in denied and warnings_for(store, item["id"], labs):
                continue
            result.append({**item, "origin_project": origin, "origin_project_title": title})
    return result


def annotate(store: Store, project: str, items: list[dict], labs: dict | None = None) -> list[dict]:
    """Add warnings and the reuse state to work from other projects; drop work a steward denied."""
    labs = {} if labs is None else labs
    result = []
    for item in items:
        if "origin_project" in item and "reuse" not in item:
            warnings = warnings_for(store, item["id"], labs)
            item = {**item, "warnings": warnings, "reuse": reuse_state(store.connection, item["id"], project, warnings)}
        if item.get("reuse") != "denied":
            result.append(item)
    return result


def cross_project_candidates(store: Store, project: str) -> list[dict]:
    return annotate(store, project, foreign_resources(store, project))


def _short(text: str, limit: int = 90) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def option_label(store: Store, item: dict) -> str:
    label = item["title"] + " · " + item["id"]
    if "origin_project" not in item:
        return label
    label += " · from " + item["origin_project_title"]
    if warnings := item["warnings"]:
        count = len(warnings)
        details = "; ".join(_short(" ".join(w["detail"].split())) for w in warnings)
        label += f" · {count} warning{'s' if count != 1 else ''}: {details}"
    return label


def waiting_question(item: dict, reference_only: bool = False) -> tuple[str, list[tuple[str, str]]]:
    """The prompt and options that tell a researcher the steward must decide on reusing ``item``."""
    details = "; ".join(" ".join(w["detail"].split()) for w in item["warnings"])
    noun = "procedure" if item["kind"] == "procedure" else "analysis app"
    alternative = "continue without it" if reference_only else "create a new one"
    prompt = (f"A lab steward must decide whether {item['title']} from {item['origin_project_title']} "
              f"can be reused here ({details}). Ask your PI, then submit again, or {alternative}.")
    return prompt, [(item["id"], f"Use {item['title']} once the PI allows it"),
                    ("new", f"Continue without a {noun}" if reference_only else f"Create a new {noun} instead")]


def request_decision(db: sqlite3.Connection, resource_id: str, target_project: str, actor: str) -> None:
    db.execute("INSERT OR IGNORE INTO memory_reuse_requests (resource_id, target_project, requested_by) "
               "VALUES (?, ?, ?)", (resource_id, target_project, actor))


DEMO_LAB = "memory-demo-lab"
DEMO_STEWARD = "Demo PI"
DEMO_PROJECTS = ("Vitamin B12 assay", "Caffeine assay")
DEMO_EVENT = "Replaced the deuterium lamp after intensity drift."


def seed_demo(store: Store) -> dict:
    """Create the memory demo lab once: two projects, a released procedure and a later lamp replacement.

    The procedure runs on the first project's root experiment, which names the lab's instruments. The lamp
    event follows the release, so the second project sees a warning when it considers reusing the procedure.
    """
    from . import investigations, memory
    from .artifacts import ARTIFACT_EXAMPLES
    from .context import lab_from_dict
    from .workorders import WorkOrders
    examples = Path(__file__).with_name("examples")
    if not examples.is_dir():
        examples = Path(__file__).resolve().parents[2] / "examples"
    try:
        lab, _ = store.get_lab(DEMO_LAB)
    except NotFound:
        data = json.loads((examples / "uvvis-lab.json").read_text(encoding="utf-8"))
        lab = lab_from_dict({**data, "id": DEMO_LAB, "name": "Memory demo lab"})
        store.put_lab(lab)
    instruments = tuple(i.id for i in lab.instruments)
    first, second = (investigations.register(store, title, lab_id=DEMO_LAB)["id"] for title in DEMO_PROJECTS)
    # The demo procedure's checks need the root experiment to name the instrument it uses.
    for project in (first, second):
        root, _ = store.get_experiment(project)
        if root.instrument_ids != instruments:
            store.put_experiment(replace(root, instrument_ids=instruments), allow_unassigned=True)
    memory.add_steward(store, DEMO_LAB, DEMO_STEWARD, DEMO_STEWARD)
    orders = WorkOrders(store)
    row = store.connection.execute("SELECT id FROM work_orders WHERE experiment_id=? AND kind='procedure' "
                                   "AND status='released' ORDER BY rowid LIMIT 1", (first,)).fetchone()
    if row:
        order = row["id"]
    else:
        # The example's second step cites an experiment document; the demo project has only the lab's SOP.
        procedure = json.loads(json.dumps(ARTIFACT_EXAMPLES["procedure"]).replace("b12-protocol", "sop-cuvette"))
        order = orders.create(first, "procedure", "Absorbance reading with the demo spectrophotometer").id
        orders.claim(order, "Demo author")
        if not orders.submit(order, "Demo author", procedure).passed:
            raise LabMemoryError("The demo procedure failed its checks.")
        orders.approve(order, DEMO_STEWARD, 1)
    event = store.connection.execute("SELECT id FROM memory_nodes WHERE lab_id=? AND kind='maintenance' "
                                     "AND json_extract(body,'$.text')=?", (DEMO_LAB, DEMO_EVENT)).fetchone()
    if event:
        event = event["id"]
    else:
        event = memory.add_maintenance(store, DEMO_LAB, instruments[0], DEMO_STEWARD, DEMO_EVENT)["id"]
    return {"lab_id": DEMO_LAB, "projects": [first, second], "procedure": order, "maintenance": event,
            "steward": DEMO_STEWARD}
