from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from labfactory import investigations, memory, memory_reuse
from labfactory.context import ContextError, Document, lab_from_dict
from labfactory.store import NotFound
from labfactory.workorders import WorkOrders

LAB = "emory-biophys"


def _release_procedure(store, project, title, citations=("sop-cuvette",)):
    orders = WorkOrders(store)
    order = orders.create(project, "procedure", title)
    orders.claim(order.id, "Author")
    assert orders.submit(order.id, "Author", {"steps": [{"text": "Record the reading.",
                                                          "citations": list(citations)}]}).passed
    assert orders.approve(order.id, "Reviewer", 1).status == "released"
    return order.id


@pytest.fixture
def lab(store, uvvis_lab_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    memory.add_steward(store, LAB, "pi", "pi")
    a = investigations.register(store, "Vitamin study", lab_id=LAB)["id"]
    b = investigations.register(store, "Riboflavin study", lab_id=LAB)["id"]
    order = _release_procedure(store, a, "Optical handling")
    return SimpleNamespace(a=a, b=b, order=order, data=uvvis_lab_dict)


def _change_firmware(store, data, firmware="2.4.0"):
    changed = deepcopy(data)
    changed["instruments"][0]["firmware"] = firmware
    store.put_lab(lab_from_dict(changed))


def _candidate(store, lab):
    found = [c for c in memory_reuse.cross_project_candidates(store, lab.b) if c["id"] == lab.order]
    return found[0] if found else None


def _codes(warnings):
    return [w["code"] for w in warnings]


def test_clean_candidate_is_offered_and_allowed(store, lab):
    candidate = _candidate(store, lab)
    assert candidate["kind"] == "procedure" and candidate["status"] == "released"
    assert (candidate["origin_project"], candidate["warnings"], candidate["reuse"]) == (lab.a, [], "allowed")
    assert all(c["origin_project"] != lab.a or c["id"] != lab.order
               for c in memory_reuse.cross_project_candidates(store, lab.a))


def test_firmware_change_warns_and_needs_decision(store, lab):
    _change_firmware(store, lab.data)
    warnings = memory_reuse.warnings_for(store, lab.order)
    assert _codes(warnings) == ["instrument_changed"] and warnings[0]["instrument_id"] == "uvvis-1"
    assert _candidate(store, lab)["reuse"] == "needs_decision"
    removed = deepcopy(lab.data)
    removed["instruments"] = []
    store.put_lab(lab_from_dict(removed))
    assert "removed" in memory_reuse.warnings_for(store, lab.order)[0]["detail"]


def test_maintenance_and_calibration_warnings(store, lab):
    maintenance = memory.add_maintenance(store, LAB, "uvvis-1", "tech", "Replaced the deuterium lamp.")
    calibration = memory.add_calibration(store, LAB, "uvvis-1", "tech", {
        "performed_at": "2026-11-20", "performed_by": "tech", "curve": {"slope": 1.0}})
    assert _codes(memory_reuse.warnings_for(store, lab.order)) == ["maintenance"]
    memory.promote(store, calibration["id"], "pi")
    warnings = memory_reuse.warnings_for(store, lab.order)
    assert _codes(warnings) == ["calibration_changed", "maintenance"]
    assert all(w["instrument_id"] == "uvvis-1" for w in warnings)
    memory.dismiss(store, maintenance["id"], "pi", "Logged on the wrong instrument.")
    assert _codes(memory_reuse.warnings_for(store, lab.order)) == ["calibration_changed"]
    assert _candidate(store, lab)["reuse"] == "needs_decision"


def test_expired_lot_warns(store, lab):
    calibration = memory.add_calibration(store, LAB, "uvvis-1", "tech", {
        "performed_at": "2019-06-01", "performed_by": "tech", "curve": {"slope": 1.0},
        "standard": {"name": "Cyanocobalamin", "lot": "L-42", "expires": "2020-01-01"}})
    memory.promote(store, calibration["id"], "pi")
    warnings = memory_reuse.warnings_for(store, lab.order)
    assert _codes(warnings) == ["calibration_changed", "lot_expired"]
    assert "L-42" in warnings[1]["detail"] and "2020-01-01" in warnings[1]["detail"]


def test_retired_note_cited_by_release_warns(store, lab):
    note = memory.add_note(store, LAB, "tech", "Warm the lamp for 20 minutes.")
    memory.promote(store, note["id"], "pi")
    order = _release_procedure(store, lab.a, "Lamp warm-up", citations=(f"memory:{note['id']}",))
    assert memory_reuse.warnings_for(store, order) == []
    memory.retire(store, note["id"], "pi", "Superseded by the new lamp.")
    assert _codes(memory_reuse.warnings_for(store, order)) == ["retired_note"]


def test_allow_expires_when_warnings_change(store, lab):
    _change_firmware(store, lab.data)
    decided = memory_reuse.decide_reuse(store, lab.order, lab.b, "pi", "allow", "Firmware change is cosmetic.")
    assert decided["reuse"] == "allowed"
    assert decided["warnings_digest"] == memory_reuse.warnings_digest(memory_reuse.warnings_for(store, lab.order))
    assert _candidate(store, lab)["reuse"] == "allowed"
    memory.add_maintenance(store, LAB, "uvvis-1", "tech", "Replaced the lamp.")
    assert _candidate(store, lab)["reuse"] == "needs_decision"


def test_deny_drops_candidate(store, lab):
    _change_firmware(store, lab.data)
    with pytest.raises(ContextError):
        memory_reuse.decide_reuse(store, lab.order, lab.b, "pi", "maybe", "Unsure.")
    memory_reuse.decide_reuse(store, lab.order, lab.b, "pi", "deny", "The new firmware changes the gain.")
    assert _candidate(store, lab) is None
    warnings = memory_reuse.warnings_for(store, lab.order)
    assert memory_reuse.reuse_state(store.connection, lab.order, lab.b, warnings) == "denied"


def test_non_steward_cannot_decide(store, lab):
    _change_firmware(store, lab.data)
    with pytest.raises(memory.NotSteward):
        memory_reuse.decide_reuse(store, lab.order, lab.b, "student", "allow", "Looks fine.")
    assert not store.connection.execute("SELECT 1 FROM memory_reuse_decisions").fetchone()


def test_shared_workspace_projects_do_not_share(store):
    a = investigations.register(store, "Trace archive")["id"]
    b = investigations.register(store, "Trace review")["id"]
    root, _ = store.get_experiment(a)
    store.put_experiment(replace(root, documents=(Document("worksheet", "sop", "Worksheet", "Lab notebook",
                                                           "Record each reading."),)), allow_unassigned=True)
    _release_procedure(store, a, "Optical handling", citations=("worksheet",))
    assert memory.is_shared_lab(store, store.get_experiment(b)[0].lab_id)
    assert memory_reuse.cross_project_candidates(store, b) == []



def test_a_shared_workspace_takes_no_lab_wide_memory(store):
    a = investigations.register(store, "Trace archive")["id"]
    b = investigations.register(store, "Trace review")["id"]
    shared = store.get_experiment(a)[0].lab_id
    assert shared == store.get_experiment(b)[0].lab_id
    with pytest.raises(memory.LabMemoryError, match="stays with each project"):
        memory.add_steward(store, shared, "Someone", "Someone")
    for write in (lambda: memory.add_note(store, shared, "Someone", "Project A: use 2x dilution."),
                  lambda: memory.add_convention(store, shared, "Someone", "Label every tube.")):
        with pytest.raises(memory.LabMemoryError, match="stays with each project"):
            write()
    root, _ = store.get_experiment(a)
    store.put_experiment(replace(root, documents=(Document("worksheet", "sop", "Worksheet", "Lab notebook",
                                                           "Record each reading."),)), allow_unassigned=True)
    _release_procedure(store, a, "Optical handling", citations=("worksheet",))
    node = store.connection.execute("SELECT id FROM memory_nodes WHERE lab_id=? AND kind='protocol'",
                                    (shared,)).fetchone()["id"]
    with pytest.raises(memory.LabMemoryError, match="stays with each project"):
        memory.promote(store, node, "Someone")
    lab, _ = store.lab_for_experiment(store.get_experiment(b)[0])
    assert not [doc.id for doc in lab.documents if doc.id.startswith("memory:")]

def test_investigation_waits_for_steward(store, lab):
    _change_firmware(store, lab.data)
    req = dict(project_id=lab.b, objective="Optical handling", request_id=str(uuid4()), choices={})
    result = investigations.resolve(store, "Reviewer", req)
    assert result["field"] == "procedure"
    assert result["question"] == (
        "A lab steward must decide whether Optical handling from Vitamin study can be reused here "
        "(Instrument uvvis-1 changed since release (firmware, limits or commands).). "
        "Ask your PI, then submit again, or create a new one.")
    assert result["options"] == [{"id": lab.order, "title": "Use Optical handling once the PI allows it"},
                                 {"id": "new", "title": "Create a new procedure instead"}]
    assert result["message"] == "A lab steward must decide whether this work from another project can be reused here."
    waiting, = result["needs_decision"]
    assert (waiting["id"], waiting["kind"], waiting["title"], waiting["origin_project"]) == (
        lab.order, "procedure", "Optical handling", lab.a)
    assert _codes(waiting["warnings"]) == ["instrument_changed"]
    assert not store.connection.execute("SELECT 1 FROM research_investigations").fetchone()
    assert [tuple(r) for r in store.connection.execute(
        "SELECT resource_id, target_project, requested_by FROM memory_reuse_requests")] == [(lab.order, lab.b, "Reviewer")]
    again = investigations.resolve(store, "Reviewer", {**req, "choices": {"procedure": lab.order}})
    assert {k: again[k] for k in ("question", "field", "options")} == {k: result[k] for k in ("question", "field", "options")}
    assert store.connection.execute("SELECT COUNT(*) FROM memory_reuse_requests").fetchone()[0] == 1
    memory_reuse.decide_reuse(store, lab.order, lab.b, "pi", "allow", "Checked the firmware notes.")
    procedure, = investigations.resolve(store, "Reviewer", req)["resources"]
    assert (procedure["id"], procedure["origin_project"], procedure["reused"]) == (lab.order, lab.a, True)


def test_researcher_can_create_new_work_while_waiting(store, lab):
    _change_firmware(store, lab.data)
    req = dict(project_id=lab.b, objective="Optical handling", request_id=str(uuid4()), choices={})
    assert investigations.resolve(store, "Reviewer", req)["field"] == "procedure"
    procedure, = investigations.resolve(store, "Reviewer", {**req, "choices": {"procedure": "new"}})["resources"]
    assert procedure["id"] != lab.order and procedure["reused"] is False and "origin_project" not in procedure


def test_own_project_match_skips_cross_project_work(store, lab, monkeypatch):
    own = _release_procedure(store, lab.b, "Optical handling")

    def fail(*args, **kwargs):
        raise AssertionError("cross-project work was computed")
    for name in ("warnings_for", "cross_project_candidates", "foreign_resources", "annotate"):
        monkeypatch.setattr(memory_reuse, name, fail)
    procedure, = _resolve(store, lab.b, "Optical handling")["resources"]
    assert procedure["id"] == own


def test_resolve_loads_each_lab_once(store, lab, monkeypatch):
    for title in ("Cuvette rinse", "Cuvette drying", "Cuvette storage"):
        _release_procedure(store, lab.a, title)
    loads = []
    original = store.get_lab

    def counting(lab_id, *args):
        loads.append(lab_id)
        return original(lab_id, *args)
    monkeypatch.setattr(store, "get_lab", counting)
    question = _resolve(store, lab.b, "Cuvette procedure")
    assert len(question["options"]) == 4
    assert loads.count(LAB) <= 1


def _resolve(store, project, objective, **choices):
    return investigations.resolve(store, "Reviewer", dict(project_id=project, objective=objective,
                                                          request_id=str(uuid4()), choices=choices))


def test_own_project_match_is_still_picked(store, lab):
    own = _release_procedure(store, lab.b, "Optical handling")
    procedure, = _resolve(store, lab.b, "Optical handling")["resources"]
    assert (procedure["id"], procedure["reused"]) == (own, True) and "origin_project" not in procedure


def test_release_without_basis_needs_decision(store, lab):
    archive = investigations.register(store, "Archive study", lab_id=LAB)["id"]
    order = _release_procedure(store, archive, "Lamp check")
    with store.transaction() as db:
        # A release from before lab memory existed has no recorded basis.
        db.execute("DELETE FROM memory_release_basis WHERE resource_id=?", (order,))
    assert memory_reuse.warnings_for(store, order) == [{
        "code": "no_release_basis",
        "detail": "Released before lab memory recorded which instruments and calibration it relied on."}]
    assert _codes(memory_reuse.warnings_for(store, "WO-404")) == ["no_release_basis"]
    candidate, = [c for c in memory_reuse.cross_project_candidates(store, lab.b) if c["id"] == order]
    assert (candidate["origin_project"], candidate["reuse"]) == (archive, "needs_decision")


def test_question_names_origin_project_and_warnings(store, lab):
    rinse = _release_procedure(store, lab.a, "Cuvette rinse")
    dry = _release_procedure(store, lab.a, "Cuvette drying")
    _change_firmware(store, lab.data)
    question = _resolve(store, lab.b, "Cuvette procedure")
    assert question["field"] == "procedure"
    labels = {option["id"]: option["title"] for option in question["options"]}
    detail = "Instrument uvvis-1 changed since release (firmware, limits or commands)."
    assert labels[rinse] == f"Cuvette rinse · {rinse} · from Vitamin study · 1 warning: {detail}"
    assert labels[dry] == f"Cuvette drying · {dry} · from Vitamin study · 1 warning: {detail}"
    memory.add_maintenance(store, LAB, "uvvis-1", "tech", "Replaced the lamp " + "and realigned the optics " * 10)
    label = {o["id"]: o["title"] for o in _resolve(store, lab.b, "Cuvette procedure")["options"]}[rinse]
    assert " · 2 warnings: Instrument uvvis-1 changed" in label and label.endswith("…") and "\n" not in label
    assert not store.connection.execute("SELECT 1 FROM memory_reuse_requests").fetchone()


def test_steward_can_decide_on_release_without_memory_node(store, lab):
    db = store.connection
    node = memory.node_id(LAB, "protocol", "work_order", lab.order)
    with store.transaction():
        db.execute("DELETE FROM memory_release_basis WHERE resource_id=?", (lab.order,))
        db.execute("DELETE FROM memory_edges WHERE src=? OR dst=?", (node, node))
        db.execute("DELETE FROM memory_nodes WHERE id=?", (node,))
    req = dict(project_id=lab.b, objective="Optical handling", request_id=str(uuid4()), choices={})
    waiting, = investigations.resolve(store, "Reviewer", req)["needs_decision"]
    assert _codes(waiting["warnings"]) == ["no_release_basis"]
    with pytest.raises(memory.NotSteward):
        memory_reuse.decide_reuse(store, lab.order, lab.b, "student", "allow", "Looks fine.")
    assert not db.execute("SELECT 1 FROM memory_nodes WHERE id=?", (node,)).fetchone()
    with pytest.raises(NotFound):
        memory_reuse.decide_reuse(store, "WO-404", lab.b, "pi", "allow", "Unknown order.")
    decided = memory_reuse.decide_reuse(store, lab.order, lab.b, "pi", "allow", "Checked the archived release.")
    assert decided["reuse"] == "allowed" and memory.get_node(db, node)["project_id"] == lab.a
    procedure, = investigations.resolve(store, "Reviewer", req)["resources"]
    assert (procedure["id"], procedure["origin_project"]) == (lab.order, lab.a)
