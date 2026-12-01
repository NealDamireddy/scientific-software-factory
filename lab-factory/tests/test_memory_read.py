from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from labfactory import investigations, memory, memory_read, memory_reuse
from labfactory.context import lab_from_dict
from labfactory.workorders import WorkOrders

LAB = "emory-biophys"


def _release(store, project, title):
    orders = WorkOrders(store)
    order = orders.create(project, "procedure", title)
    orders.claim(order.id, "Author")
    assert orders.submit(order.id, "Author", {"steps": [{"text": "Record the reading.",
                                                          "citations": ["sop-cuvette"]}]}).passed
    assert orders.approve(order.id, "Reviewer", 1).status == "released"
    return order.id


def _run(store, protocol, instrument, outcome, ref):
    db = store.connection
    with store.transaction():
        run = memory.add_node(db, lab_id=LAB, kind="run", body={"outcome": outcome}, actor="Sam",
                              source_kind="b12_result", source_ref=ref, ref=ref)
        memory.link(db, run, protocol, "ran")
        memory.link(db, run, memory.instrument_node(db, LAB, instrument), "uses_instrument")
    return run


@pytest.fixture
def lab(store, uvvis_lab_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    memory.add_steward(store, LAB, "pi", "pi")
    a = investigations.register(store, "Vitamin study", lab_id=LAB)["id"]
    b = investigations.register(store, "Riboflavin study", lab_id=LAB)["id"]
    order = _release(store, a, "Optical handling")
    protocol = memory.node_id(LAB, "protocol", "work_order", order)
    return SimpleNamespace(a=a, b=b, order=order, protocol=protocol, data=uvvis_lab_dict)


def test_overview_counts_and_instrument_rollup(store, lab):
    first = _run(store, lab.protocol, "uvvis-1", "estimated", "1")
    _run(store, lab.protocol, "uvvis-1", "withheld", "2")
    instrument = memory.node_id(LAB, "instrument", "lab", "uvvis-1")
    verified = memory.add_note(store, LAB, "tech", "Warm the lamp.", about=(instrument,))
    memory.promote(store, verified["id"], "pi")
    memory.add_note(store, LAB, "tech", "Odd drift today.", about=(instrument,))
    convention = memory.add_convention(store, LAB, "tech", "Label every cuvette.")
    memory.promote(store, convention["id"], "pi")
    memory.add_convention(store, LAB, "tech", "Unverified rule.")
    calibration = memory.add_calibration(store, LAB, "uvvis-1", "tech", {
        "performed_at": "2026-11-20", "performed_by": "tech", "curve": {"slope": 1.0}})
    memory.promote(store, calibration["id"], "pi")
    view = memory_read.overview(store, LAB)
    assert (view["lab_id"], view["shared"], view["stewards"]) == (LAB, False, ["pi"])
    assert view["counts"]["run"] == {"observed": 2}
    assert view["counts"]["note"] == {"verified": 1, "observed": 1}
    assert view["counts"]["convention"] == {"verified": 1, "observed": 1}
    rollup = {i["id"]: i for i in view["instruments"]}["uvvis-1"]
    assert (rollup["node_id"], rollup["runs"], rollup["estimated"], rollup["withheld"]) == (instrument, 2, 1, 1)
    assert (rollup["verified_notes"], rollup["observed_notes"]) == (1, 1)
    assert rollup["current_calibration"] == calibration["id"]
    assert [c["id"] for c in view["conventions"]] == [convention["id"]]
    assert all(n["verified"] for n in view["conventions"]) and first
    assert all(i["id"] != "uvvis-1" or i["node_id"] for i in view["instruments"])


def test_overview_instrument_without_node_has_no_node_id(store, uvvis_lab_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    view = memory_read.overview(store, LAB)
    assert all(i["node_id"] is None and i["runs"] == 0 for i in view["instruments"])


def test_node_detail_depth_two_reaches_runs_through_protocol(store, lab):
    run = _run(store, lab.protocol, "uvvis-1", "estimated", "1")
    note = memory.add_note(store, LAB, "tech", "Rinse twice.", "correction", about=(lab.protocol,))
    one = memory_read.node_detail(store, note["id"])
    assert [(e["kind"], e["direction"], e["node"]["id"]) for e in one["edges"]] == [("about", "out", lab.protocol)]
    assert "outcomes" not in one
    two = memory_read.node_detail(store, note["id"], depth=2)
    ids = [e["node"]["id"] for e in two["edges"]]
    assert run in ids and len(ids) == len(set(ids)) and note["id"] not in ids
    reached = next(e for e in two["edges"] if e["node"]["id"] == run)
    assert (reached["kind"], reached["direction"], reached["via"], reached["depth"]) == ("ran", "in", lab.protocol, 2)
    assert all("label" in e["node"] or e["node"]["verified"] for e in two["edges"])
    assert memory_read.node_detail(store, note["id"], depth=99)["node"]["id"] == note["id"]
    assert memory_read.node_detail(store, note["id"], depth=0)["edges"] == one["edges"]


def test_outcomes_split_estimated_and_withheld(store, lab):
    for i, outcome in enumerate(["estimated", "estimated", "withheld", "estimated", "withheld", "estimated", "estimated"]):
        _run(store, lab.protocol, "uvvis-1", outcome, str(i))
    failure = memory.add_note(store, LAB, "tech", "Lamp died mid-run.", "failure", about=(lab.protocol,))
    memory.add_note(store, LAB, "tech", "General remark.", about=(lab.protocol,))
    found = memory_read.node_detail(store, lab.protocol)["outcomes"]
    assert (found["runs"], found["estimated"], found["withheld"]) == (7, 5, 2)
    assert len(found["recent"]) == 5 and [r["source"]["ref"] for r in found["recent"]] == ["6", "5", "4", "3", "2"]
    assert [n["id"] for n in found["failures"]] == [failure["id"]]
    instrument = memory.node_id(LAB, "instrument", "lab", "uvvis-1")
    assert memory_read.node_detail(store, instrument)["outcomes"]["runs"] == 7
    assert memory_read.outcomes(store.connection, memory.get_node(store.connection, failure["id"]))["runs"] == 0


def _request_reuse(store, lab):
    changed = deepcopy(lab.data)
    changed["instruments"][0]["firmware"] = "2.4.0"
    store.put_lab(lab_from_dict(changed))
    investigations.resolve(store, "Reviewer", dict(project_id=lab.b, objective="Optical handling",
                                                   request_id=str(uuid4()), choices={}))


def test_queue_lists_observed_and_pending_reuse(store, lab):
    note = memory.add_note(store, LAB, "tech", "Check the slit.")
    older = memory.add_convention(store, LAB, "tech", "Wear gloves.")
    done = memory.add_note(store, LAB, "tech", "Already handled.")
    memory.promote(store, done["id"], "pi")
    _request_reuse(store, lab)
    found = memory_read.queue(store, LAB)
    ids = [n["id"] for n in found["observed"]]
    assert note["id"] in ids and older["id"] in ids and done["id"] not in ids
    assert all(n["label"] == memory.UNVERIFIED_LABEL for n in found["observed"])
    assert [n["id"] for n in found["verified"]] == [done["id"]]
    (request,) = found["reuse"]
    assert (request["resource_id"], request["target_project"], request["requested_by"]) == (lab.order, lab.b, "Reviewer")
    assert [w["code"] for w in request["warnings"]] == ["instrument_changed"]


def test_queue_drops_reuse_after_decision(store, lab):
    _request_reuse(store, lab)
    assert len(memory_read.queue(store, LAB)["reuse"]) == 1
    memory_reuse.decide_reuse(store, lab.order, lab.b, "pi", "allow", "Firmware change is cosmetic.")
    assert memory_read.queue(store, LAB)["reuse"] == []


def test_queue_reuse_entry_names_titles(store, lab):
    _request_reuse(store, lab)
    (request,) = memory_read.queue(store, LAB)["reuse"]
    assert (request["resource_title"], request["target_project_title"], request["origin_project_title"]) == (
        "Optical handling", "Riboflavin study", "Vitamin study")


def test_runs_are_not_steward_items(store, lab):
    run = _run(store, lab.protocol, "uvvis-1", "estimated", "1")
    assert run not in [n["id"] for n in memory_read.queue(store, LAB)["observed"]]
    with pytest.raises(memory.LabMemoryError):
        memory.promote(store, run, "pi")


def test_queue_lists_are_capped_newest_first(store, lab):
    db = store.connection
    with store.transaction():
        for i in range(105):
            memory.add_node(db, lab_id=LAB, kind="note", body={"text": f"n{i}", "note_type": "general"},
                            actor="tech", source_kind="manual", source_ref=str(i))
    observed = memory_read.queue(store, LAB)["observed"]
    assert len(observed) == 100 and observed[0]["body"]["text"] == "n104"


def test_node_detail_caps_edges(store, lab):
    db = store.connection
    with store.transaction():
        for i in range(230):
            run = memory.add_node(db, lab_id=LAB, kind="run", body={"outcome": "estimated"}, actor="Sam",
                                  source_kind="b12_result", source_ref=str(i), ref=str(i))
            memory.link(db, run, lab.protocol, "ran")
            memory.link(db, lab.protocol, run, "derived_from")
    detail = memory_read.node_detail(store, lab.protocol, depth=3)
    assert len(detail["edges"]) == 200 and detail["truncated"] is True
    assert memory_read.node_detail(store, memory.node_id(LAB, "instrument", "lab", "uvvis-1"))["truncated"] is False


def test_imported_runs_are_not_withheld(store, lab):
    _run(store, lab.protocol, "uvvis-1", "estimated", "1")
    db = store.connection
    with store.transaction():
        imported = memory.add_node(db, lab_id=LAB, kind="run", body={"format": "rainbow", "instrument_match": "given"},
                                   actor="tech", source_kind="import", source_ref="digest")
        memory.link(db, imported, memory.instrument_node(db, LAB, "uvvis-1"), "uses_instrument")
    rollup = {i["id"]: i for i in memory_read.overview(store, LAB)["instruments"]}["uvvis-1"]
    assert (rollup["runs"], rollup["estimated"], rollup["withheld"]) == (2, 1, 0)
    found = memory_read.node_detail(store, memory.node_id(LAB, "instrument", "lab", "uvvis-1"))["outcomes"]
    assert (found["runs"], found["estimated"], found["withheld"]) == (2, 1, 0)
