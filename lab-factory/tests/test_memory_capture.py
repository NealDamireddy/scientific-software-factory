from copy import deepcopy
from dataclasses import replace
import json
from uuid import uuid4

import pytest

from labfactory import analysis_requests, investigations, memory, procedure_drafts, tabular_service
from labfactory.artifacts import ARTIFACT_EXAMPLES
from labfactory.context import canonical_digest, experiment_from_dict, lab_from_dict, to_dict
from labfactory.workorders import WorkOrders

LAB = "emory-biophys"


@pytest.fixture
def orders(store, uvvis_lab_dict, b12_experiment_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    store.put_experiment(experiment_from_dict(b12_experiment_dict))
    return WorkOrders(store)


def _in_review(orders):
    order = orders.create("b12-vial-a", "run_plan", "Read absorbance")
    orders.claim(order.id, "codex")
    assert orders.submit(order.id, "codex", deepcopy(ARTIFACT_EXAMPLES["run_plan"])).passed
    return order.id


def _edges(store, src):
    return {(row["dst"], row["kind"]) for row in store.connection.execute(
        "SELECT dst, kind FROM memory_edges WHERE src=?", (src,))}


def _basis(store, resource_id):
    return [tuple(row) for row in store.connection.execute(
        "SELECT instrument_id, submission, instrument_digest, calibration_node FROM memory_release_basis "
        "WHERE resource_id=? ORDER BY instrument_id", (resource_id,))]


def _digest(uvvis_lab_dict, instrument_id="uvvis-1"):
    return canonical_digest(to_dict(lab_from_dict(uvvis_lab_dict).instrument(instrument_id)))


def test_approve_records_protocol_node_and_release_basis(orders, store, uvvis_lab_dict):
    memory.add_steward(store, LAB, "pi", "pi")
    calibration = memory.add_calibration(store, LAB, "uvvis-1", "tech", {
        "performed_at": "2026-11-01", "performed_by": "tech", "curve": {"slope": 1.0}})
    memory.promote(store, calibration["id"], "pi")
    id = _in_review(orders)
    assert orders.approve(id, "pi", 1).status == "released"
    node = memory.node_id(LAB, "protocol", "work_order", id)
    got = memory.get_node(store.connection, node)
    assert (got["kind"], got["ref"], got["project_id"], got["status"]) == ("protocol", id, "b12-vial-a", "observed")
    assert got["body"] == {"title": "Read absorbance", "resource_kind": "run_plan"}
    assert got["source"]["kind"] == "work_order" and got["source"]["ref"] == id
    assert _basis(store, id) == [("uvvis-1", 1, _digest(uvvis_lab_dict), calibration["id"])]
    assert _edges(store, node) == {(memory.instrument_node(store.connection, LAB, "uvvis-1"), "uses_instrument")}


def test_reject_records_observed_correction(orders, store):
    id = _in_review(orders)
    reason = "Use a quartz cuvette below 340 nm."
    orders.reject(id, "pi", 1, reason)
    note = memory.get_node(store.connection, memory.node_id(LAB, "note", "rejection", f"{id}#1"))
    assert note["body"] == {"text": reason, "note_type": "correction"}
    assert (note["status"], note["verified"], note["actor"]) == ("observed", False, "pi")
    assert note["label"] == memory.UNVERIFIED_LABEL
    assert _edges(store, note["id"]) == {(memory.node_id(LAB, "protocol", "work_order", id), "about"),
                                         (memory.instrument_node(store.connection, LAB, "uvvis-1"), "about")}
    assert _basis(store, id) == []


def _tabular_request():
    return {
        "objective": "Estimate original sample concentration", "protocol": "Use the calibration and row factor.\n",
        "protocol_name": "method.md", "csv_name": "batch.csv", "unit": "mg/L original",
        "mapping": {"id": "vial", "role": "kind", "signal": "area", "known": "standard level", "factor": "factor"},
        "control_expected": 5.392, "control_tolerance": 0.0137,
        "csv": "vial,kind,area,standard level,factor\ns1,standard,10,1,1\ns2,standard,100,10,1\n"
               "control-vial,control,53.92,,1\nunknown-a,unknown,70.123,,2\n",
    }


def _tabular_artifact():
    return {"source": "def analyze(standards, signal, factor):\n    return signal * factor / 10",
            "explanation": "Convert response to original concentration.", "tests": [
                {"label": "Equal volume", "standards": [], "signal": 20, "factor": 1, "expected": 2},
                {"label": "Dilution", "standards": [], "signal": 60, "factor": 2, "expected": 12}]}


def _release_tabular(store, request):
    key = tabular_service.create_order(store, "Reviewer", request)["id"]
    orders = WorkOrders(store)
    orders.claim(key, "W")
    assert orders.submit(key, "W", _tabular_artifact()).passed
    orders.approve(key, "R", 1)
    return key


@pytest.mark.parametrize("selection", ["project_id", "research_context"])
def test_tabular_order_memory_lab_comes_from_project(store, uvvis_lab_dict, selection):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    project = investigations.register(store, "Vitamin study", lab_id=LAB)["id"]
    root, _ = store.get_experiment(project)
    store.put_experiment(replace(root, instrument_ids=("uvvis-1",)), allow_unassigned=True)
    extra = {"project_id": project} if selection == "project_id" else {"research_context": {"experiment_id": project}}
    key = _release_tabular(store, {**_tabular_request(), **extra})
    got = memory.get_node(store.connection, memory.node_id(LAB, "application", "work_order", key))
    assert (got["lab_id"], got["project_id"], got["body"]["resource_kind"]) == (LAB, project, "analysis_app")
    assert not store.connection.execute(
        "SELECT 1 FROM memory_nodes WHERE lab_id=?", (tabular_service.LAB.id,)).fetchone()
    assert _basis(store, key) == [("uvvis-1", 1, _digest(uvvis_lab_dict), None)]


def test_unresolvable_project_falls_back_to_pinned_lab(store):
    key = _release_tabular(store, _tabular_request())
    got = memory.get_node(store.connection, memory.node_id(tabular_service.LAB.id, "application", "work_order", key))
    assert (got["lab_id"], got["project_id"]) == (tabular_service.LAB.id, None)
    assert _basis(store, key) == []
    orders = WorkOrders(store)
    order = orders.get(key)
    from labfactory import memory_capture
    assert memory_capture.memory_lab(store, "missing-project", order.lab_id) == order.lab_id
    assert memory_capture.project_for_order(store, order) is None


def test_superseded_procedure_links_supersedes(orders, store):
    first = procedure_drafts.create(store, "b12-vial-a", "reviewer")
    second = procedure_drafts.create(store, "b12-vial-a", "reviewer", previous=first.id)
    new = memory.node_id(LAB, "protocol", "work_order", second.id)
    old = memory.node_id(LAB, "protocol", "work_order", first.id)
    assert _edges(store, new) == {(old, "supersedes")}
    assert memory.get_node(store.connection, old)["body"] == {"title": first.objective, "resource_kind": "procedure"}
    assert not _edges(store, old)


def test_ready_app_records_application_node(orders, store, uvvis_lab_dict):
    key = analysis_requests.create(store, "reviewer", {
        "request_id": str(uuid4()), "project": {"experiment_id": "b12-vial-a"},
        "objective": "Build an offline analysis app."}, analysis_requests.APP_PREFIX)["id"]
    analysis_requests.claim(store, key, "author")
    question = {"turn": 1, "app": {"question": "Which alignment?", "summary": "Read the manual.", "html": ""}}
    assert analysis_requests.submit(store, key, "author", question)["status"] == "needs_input"
    node = memory.node_id(LAB, "application", "drift_request", key)
    assert not store.connection.execute("SELECT 1 FROM memory_nodes WHERE id=?", (node,)).fetchone()
    analysis_requests.answer(store, key, "reviewer", {"turn": 1, "answer": "Use the reference."})
    analysis_requests.claim(store, key, "author")
    html = "<!doctype html><html><body><h1>Custom output</h1></body></html>"
    ready = {"turn": 2, "app": {"question": "", "summary": "Confirmed method.", "html": html}}
    assert analysis_requests.submit(store, key, "author", ready)["status"] == "ready"
    got = memory.get_node(store.connection, node)
    assert (got["kind"], got["ref"], got["project_id"]) == ("application", key, "b12-vial-a")
    assert got["body"] == {"title": "Build an offline analysis app.", "resource_kind": "offline_app"}
    assert _basis(store, key) == [("uvvis-1", None, _digest(uvvis_lab_dict), None)]
    assert _edges(store, node) == {(memory.instrument_node(store.connection, LAB, "uvvis-1"), "uses_instrument")}
    contexts = json.loads(store.connection.execute(
        "SELECT contexts FROM drift_requests WHERE id=?", (key,)).fetchone()[0])
    assert canonical_digest(contexts[0]["lab"]["instruments"][0]) == _digest(uvvis_lab_dict)
