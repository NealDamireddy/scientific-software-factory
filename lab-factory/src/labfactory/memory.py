from __future__ import annotations

import json
import datetime
import math
import re
import sqlite3
import uuid
from dataclasses import replace

from .context import ContextError, Document, canonical_digest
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
PROMOTABLE = ("note", "convention", "calibration", "maintenance")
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


def require_own_memory(store: Store, lab_id: str) -> None:
    """Refuse lab-wide memory in a shared or built-in lab, whose projects keep memory to themselves."""
    if is_shared_lab(store, lab_id):
        raise LabMemoryError(
            f"Lab {lab_id} is shared by unrelated projects, so its memory stays with each project. It has no "
            "stewards and takes no hand-added items. Register a lab for the project to keep lab memory.")


def stewards(db: sqlite3.Connection, lab_id: str) -> list[str]:
    return [row[0] for row in db.execute(
        "SELECT person FROM memory_stewards WHERE lab_id=? ORDER BY at, person", (lab_id,))]


def require_steward(db: sqlite3.Connection, lab_id: str, person: str) -> None:
    if person not in stewards(db, lab_id):
        raise NotSteward(f"{person} is not a steward of lab {lab_id}")


def person_name(value, field: str = "actor") -> str:
    """Validate a person's name as memory stores it: 1-120 printable characters, without outer spaces."""
    name = value.strip() if isinstance(value, str) else ""
    if not 0 < len(name) <= 120 or not name.isprintable():
        raise ContextError(f"{field} must be 1-120 printable characters")
    return name


def require_finite(value, field: str = "Numbers") -> None:
    """Reject NaN and infinities anywhere in a decoded JSON value."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, float) and not math.isfinite(item):
            raise ContextError(f"{field} must be finite.")
        pending.extend(item.values() if isinstance(item, dict) else item if isinstance(item, list) else ())


def add_steward(store: Store, lab_id: str, person: str, actor: str) -> dict:
    person, actor = person_name(person, "steward"), person_name(actor)
    store.get_lab(lab_id)
    require_own_memory(store, lab_id)
    with store.transaction() as db:
        current = stewards(db, lab_id)
        if current and actor not in current:
            raise NotSteward(f"{actor} is not a steward of lab {lab_id}")
        db.execute("INSERT OR IGNORE INTO memory_stewards (lab_id, person, added_by) VALUES (?, ?, ?)",
                   (lab_id, person, actor))
        return {"lab_id": lab_id, "stewards": stewards(db, lab_id)}


def _text(value, field="text") -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 4000
            or not all(c.isprintable() or c in "\n\t" for c in value)):
        raise ContextError(f"{field} must be 1-4000 printable characters")
    return value


def _date(value, field) -> str:
    try:
        if not isinstance(value, str):
            raise ValueError
        datetime.date.fromisoformat(value)
    except ValueError:
        raise ContextError(f"{field} must be an ISO date (YYYY-MM-DD)") from None
    return value


def _check_curve(value, depth: int = 1) -> None:
    if value is None or isinstance(value, (bool, int, float)):
        return
    if isinstance(value, str):
        if len(value) > 200:
            raise ContextError("curve text must be at most 200 characters")
        return
    if not isinstance(value, (dict, list)):
        raise ContextError("curve must hold JSON values")
    if depth > 3 or len(value) > 50:
        raise ContextError("curve can nest 3 levels deep with at most 50 entries in each")
    for key in value if isinstance(value, dict) else ():
        _check_curve(key, depth)
    for item in value.values() if isinstance(value, dict) else value:
        _check_curve(item, depth + 1)


def _finite_number(value) -> bool:
    return type(value) in (int, float) and (type(value) is int or math.isfinite(value))


def _check_calibration(data) -> dict:
    if not isinstance(data, dict):
        raise ContextError("calibration must be an object")
    unknown = set(data) - {"performed_at", "performed_by", "curve", "valid_range", "standard"}
    if unknown:
        raise ContextError(f"unknown calibration keys: {', '.join(sorted(map(str, unknown)))}")
    result = {"performed_at": _date(data.get("performed_at"), "performed_at"),
              "performed_by": _text(data.get("performed_by"), "performed_by")}
    if not isinstance(data.get("curve"), dict) or not data["curve"]:
        raise ContextError("curve must be a nonempty object")
    _check_curve(data["curve"])
    require_finite(data["curve"], "curve numbers")
    result["curve"] = data["curve"]
    if "valid_range" in data:
        rng = data["valid_range"]
        if (not isinstance(rng, dict) or set(rng) != {"min", "max", "unit"}
                or not all(_finite_number(rng[k]) for k in ("min", "max"))
                or not isinstance(rng["unit"], str) or not 0 < len(rng["unit"].strip()) <= 200):
            raise ContextError("valid_range must be {min, max, unit} with finite numbers")
        result["valid_range"] = rng
    if "standard" in data:
        std = data["standard"]
        if not isinstance(std, dict) or set(std) != {"name", "lot", "expires"}:
            raise ContextError("standard must be {name, lot, expires}")
        result["standard"] = {"name": _text(std["name"], "standard name"), "lot": _text(std["lot"], "standard lot"),
                              "expires": _date(std["expires"], "standard expires")}
    return result


def _capture(store: Store, lab_id: str, kind: str, body: dict, actor: str, edges=(),
             instrument_id: str | None = None) -> dict:
    actor = person_name(actor)
    lab, _ = store.get_lab(lab_id)
    require_own_memory(store, lab_id)
    if instrument_id is not None and lab.instrument(instrument_id) is None:
        raise ContextError(f"unknown instrument {instrument_id} in lab {lab_id}")
    with store.transaction() as db:
        targets = []
        for target in edges:
            row = db.execute("SELECT lab_id FROM memory_nodes WHERE id=?", (target,)).fetchone()
            if row is None or row["lab_id"] != lab_id:
                raise ContextError(f"memory node {target} does not exist in lab {lab_id}")
            targets.append(target)
        if instrument_id is not None:
            targets.append(instrument_node(db, lab_id, instrument_id))
        node = add_node(db, lab_id=lab_id, kind=kind, body=body, actor=actor, source_kind="manual",
                        source_ref=uuid.uuid4().hex)
        edge = "calibrates" if kind == "calibration" else "about"
        for target in targets:
            link(db, node, target, edge)
        return get_node(db, node)


def add_note(store: Store, lab_id: str, actor: str, text: str, note_type: str = "general",
             about: tuple[str, ...] = ()) -> dict:
    if note_type not in NOTE_TYPES:
        raise ContextError(f"note_type must be one of {', '.join(NOTE_TYPES)}")
    if not isinstance(about, (list, tuple)) or not all(isinstance(target, str) for target in about):
        raise ContextError("about must be a list of memory node ids")
    return _capture(store, lab_id, "note", {"text": _text(text), "note_type": note_type}, actor, tuple(about))


def add_convention(store: Store, lab_id: str, actor: str, text: str) -> dict:
    return _capture(store, lab_id, "convention", {"text": _text(text)}, actor)


def add_maintenance(store: Store, lab_id: str, instrument_id: str, actor: str, text: str,
                    event: str = "maintenance", occurred_at: str | None = None) -> dict:
    if event not in ("maintenance", "incident"):
        raise ContextError("event must be maintenance or incident")
    body = {"text": _text(text), "event": event, "instrument_id": instrument_id}
    if occurred_at is not None:
        body["occurred_at"] = _date(occurred_at, "occurred_at")
    return _capture(store, lab_id, "maintenance", body, actor, instrument_id=instrument_id)


def add_calibration(store: Store, lab_id: str, instrument_id: str, actor: str, calibration: dict) -> dict:
    body = {**_check_calibration(calibration), "instrument_id": instrument_id}
    return _capture(store, lab_id, "calibration", body, actor, instrument_id=instrument_id)


def _review(store: Store, node: str, actor: str, decision: str, note: str, allowed: str) -> tuple[dict, str]:
    actor = person_name(actor)
    if not isinstance(note, str):
        raise ContextError("note must be text" if decision == "verified" else "reason must be text")
    if decision != "verified" and (not isinstance(note, str) or not note.strip()):
        raise LabMemoryError("a reason is required")
    current = get_node(store.connection, node)
    require_own_memory(store, current["lab_id"])
    require_steward(store.connection, current["lab_id"], actor)
    if current["status"] != allowed:
        raise LabMemoryError(f"only {allowed} memory can be {decision}; this node is {current['status']}")
    if decision == "verified" and current["kind"] not in PROMOTABLE:
        raise LabMemoryError(f"{current['kind']} memory cannot be promoted")
    return current, actor


def _record(db, node: str, decision: str, actor: str, note: str, revision: int | None) -> None:
    db.execute("INSERT INTO memory_reviews (node_id, decision, actor, note, lab_revision) VALUES (?,?,?,?,?)",
               (node, decision, actor, note, revision))


def promote(store: Store, node: str, actor: str, note: str = "") -> dict:
    with store.transaction() as db:
        current, actor = _review(store, node, actor, "verified", note, "observed")
        revision = None
        if current["kind"] in ("note", "convention"):
            text = current["body"]["text"]
            lab, _ = store.get_lab(current["lab_id"])
            title = f"Lab {'convention' if current['kind'] == 'convention' else 'note'}: {text[:60]}"
            document = Document(id=f"memory:{node}", kind="note", title=title,
                                source=f"Lab memory · verified by {actor}", text=text)
            kept = tuple(d for d in lab.documents if d.id != document.id)
            revision = store.put_lab(replace(lab, documents=(*kept, document)), memory_documents=True).number
        _record(db, node, "verified", actor, note, revision)
        return get_node(db, node)


def dismiss(store: Store, node: str, actor: str, reason: str) -> dict:
    with store.transaction() as db:
        _, actor = _review(store, node, actor, "dismissed", reason, "observed")
        _record(db, node, "dismissed", actor, reason, None)
        return get_node(db, node)


def retire(store: Store, node: str, actor: str, reason: str) -> dict:
    with store.transaction() as db:
        current, actor = _review(store, node, actor, "retired", reason, "verified")
        revision = None
        if current["kind"] in ("note", "convention"):
            lab, _ = store.get_lab(current["lab_id"])
            kept = tuple(d for d in lab.documents if d.id != f"memory:{node}")
            revision = store.put_lab(replace(lab, documents=kept), memory_documents=True).number
        _record(db, node, "retired", actor, reason, revision)
        return get_node(db, node)


def current_calibration(db: sqlite3.Connection, lab_id: str, instrument_id: str,
                        as_of: str | None = None) -> str | None:
    """The instrument's verified calibration now, or just before ``as_of`` (a stored UTC timestamp).

    Reviews in the same second as ``as_of`` don't count, so a replayed release
    warns about a calibration it might not have used rather than hide one.
    """
    target = node_id(lab_id, "instrument", "lab", instrument_id)
    row = db.execute(
        "SELECT n.id FROM memory_nodes n JOIN memory_edges e ON e.src=n.id AND e.kind='calibrates' "
        "JOIN memory_reviews r ON r.node_id=n.id AND r.decision='verified' AND (? IS NULL OR r.at < ?) "
        "WHERE e.dst=? AND n.kind='calibration' AND n.lab_id=? "
        "AND (SELECT decision FROM memory_reviews WHERE node_id=n.id AND (? IS NULL OR at < ?) "
        "ORDER BY id DESC LIMIT 1)='verified' "
        "ORDER BY r.id DESC LIMIT 1", (as_of, as_of, target, lab_id, as_of, as_of)).fetchone()
    return row[0] if row else None
