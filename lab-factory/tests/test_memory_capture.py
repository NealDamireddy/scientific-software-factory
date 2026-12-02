from copy import deepcopy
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


def _runs(store, source_kind):
    return [dict(r) for r in store.connection.execute(
        "SELECT * FROM memory_nodes WHERE kind='run' AND source_kind=?", (source_kind,))]


def test_b12_run_links_seeded_calibration_and_outcome(store):
    from labfactory import b12_service
    from test_b12_service import submitted

    order = b12_service.create_order(store, "Sam")["id"]
    readings = b12_service.save_readings(store, order, "Sam", [0.1020, 0.1024, 0.1028])
    candidate = submitted(store, order)
    WorkOrders(store).approve(order, "Casey", candidate.number)
    result = b12_service.run_readings(store, order, readings["id"], "Sam", candidate.number)
    (row,) = _runs(store, "b12_result")
    assert row["source_ref"] == str(readings["id"]) == row["ref"]
    run = memory.get_node(store.connection, row["id"])
    assert run["status"] == "observed"
    assert run["body"]["outcome"] == "estimated" and run["body"]["data_digest"] == result["readings_digest"]
    assert (run["body"]["actor"], run["body"]["approved_by"], run["body"]["unit"]) == ("Sam", "Casey", "mg/L")
    edges = _edges(store, row["id"])
    calibration = memory.node_id(row["lab_id"], "calibration", "builtin", "b12-sim-550-v1")
    assert (calibration, "calibrated_with") in edges
    assert (memory.node_id(row["lab_id"], "application", "work_order", order), "ran") in edges
    assert (memory.instrument_node(store.connection, row["lab_id"], "uvvis-1"), "uses_instrument") in edges
    seeded = memory.get_node(store.connection, calibration)
    assert seeded["status"] == "observed" and seeded["body"]["instrument_id"] == "uvvis-1"
    assert seeded["body"]["slope_au_per_mg_l"] == 0.0064


def test_only_procedure_releases_record_source_provenance(orders, store):
    from labfactory import b12_service
    from test_b12_service import submitted

    app = b12_service.create_order(store, "Sam")["id"]
    WorkOrders(store).approve(app, "Casey", submitted(store, app).number)
    plan = _in_review(orders)
    orders.approve(plan, "pi", 1)
    assert store.connection.execute("SELECT COUNT(*) FROM memory_release_provenance").fetchone()[0] == 0


def test_run_capture_does_not_change_receipt(store):
    from labfactory import b12_service
    from test_b12_service import submitted

    order = b12_service.create_order(store, "Sam")["id"]
    readings = b12_service.save_readings(store, order, "Sam", [0.1020, 0.1024, 0.1028])
    candidate = submitted(store, order)
    WorkOrders(store).approve(order, "Casey", candidate.number)
    b12_service.run_readings(store, order, readings["id"], "Sam", candidate.number)
    stored = json.loads(store.connection.execute("SELECT receipt FROM b12_results").fetchone()[0])
    assert set(stored) == {
        "status", "concentration_mg_l", "mean_absorbance_au", "reason", "work_order_id", "reading_id",
        "submission", "artifact_digest", "readings_digest", "calibration_id", "calibration", "calibration_digest",
        "lab_id", "lab_revision", "experiment_id", "experiment_revision", "actor", "approved_by", "worker"}


def test_tabular_withheld_run_records_withheld(store):
    key = _release_tabular(store, _tabular_request())
    bad = {"submission": 1, "csv_name": "b.csv", "csv": _tabular_request()["csv"].replace("70.123", "71.5"),
           "control_expected": 9.9, "control_tolerance": 0.0137}
    receipt = tabular_service.run(store, key, "R", bad)
    assert receipt["status"] == "withheld"
    (row,) = _runs(store, "tabular_run")
    assert row["source_ref"] == str(receipt["id"])
    body = json.loads(row["body"])
    assert body["outcome"] == "withheld" and body["data_digest"] == receipt["csv_digest"]
    assert body["results"] == [] and body["unit"] == "mg/L original"


def test_honey_run_records_run_node(store):
    from pathlib import Path
    from labfactory import honey_service
    from labfactory.agent import AgentTools

    candidate = json.loads((Path(__file__).parents[1] / "examples/honey-analysis.json").read_text())
    order = honey_service.create_order(store, "R")["id"]
    AgentTools(store).claim_work_order(order, "Writer")
    assert AgentTools(store).submit_artifact(order, "Writer", candidate)["passed"]
    WorkOrders(store).approve(order, "R", 1)
    receipt = honey_service.run(store, order, "R", [1.4940, 1.4940])
    withheld = honey_service.run(store, order, "R", [1.4, 1.4], 1)
    (row,) = [r for r in _runs(store, "honey_run") if r["source_ref"] == str(receipt["id"])]
    body = json.loads(row["body"])
    assert body["outcome"] == "estimated" and body["data_digest"] == receipt["readings_digest"]
    assert body["results"]["moisture_pct"] == 17.0
    assert json.loads([r for r in _runs(store, "honey_run") if r["source_ref"] == str(withheld["id"])][0]["body"]
                      )["outcome"] == "withheld"
    assert (memory.node_id(row["lab_id"], "application", "work_order", order), "ran") in _edges(store, row["id"])


def _history(store):
    from labfactory import b12_service
    from test_b12_service import submitted

    id = _in_review(WorkOrders(store))
    WorkOrders(store).reject(id, "pi", 1, "Use a quartz cuvette below 340 nm.")
    order = b12_service.create_order(store, "Sam")["id"]
    readings = b12_service.save_readings(store, order, "Sam", [0.1020, 0.1024, 0.1028])
    candidate = submitted(store, order)
    WorkOrders(store).approve(order, "Casey", candidate.number)
    b12_service.run_readings(store, order, readings["id"], "Sam", candidate.number)
    return id, order, readings["id"]


def _legacy_reopen(store):
    from labfactory.store import Store

    path = store.connection.execute("PRAGMA database_list").fetchone()["file"]
    db = store.connection
    db.execute("PRAGMA foreign_keys = OFF")
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'memory_%'").fetchall():
        db.execute(f"DROP TABLE {name}")
    db.commit()
    return Store(path)


def _counts(db):
    return {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("memory_nodes", "memory_edges", "memory_release_basis")}


def test_backfill_builds_memory_from_history(orders, store):
    rejected, released, reading = _history(store)
    with _legacy_reopen(store) as reopened:
        db = reopened.connection
        assert db.execute("SELECT COUNT(*) FROM memory_nodes WHERE source_ref=? AND kind IN ('protocol','application')",
                          (released,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM memory_release_basis WHERE resource_id=?", (released,)).fetchone()[0] >= 1
        note = memory.get_node(db, memory.node_id(LAB, "note", "rejection", f"{rejected}#1"))
        assert note["body"]["text"] == "Use a quartz cuvette below 340 nm."
        (run,) = db.execute("SELECT id, ref FROM memory_nodes WHERE kind='run' AND source_kind='b12_result'").fetchall()
        assert run["ref"] == str(reading)


def test_backfill_is_idempotent_on_reopen(orders, store):
    from labfactory.memory_capture import backfill

    _history(store)
    with _legacy_reopen(store) as first:
        before = _counts(first.connection)
        assert before["memory_nodes"] > 0
        assert backfill(first)["runs"] == 1
        assert _counts(first.connection) == before
        path = first.connection.execute("PRAGMA database_list").fetchone()["file"]
    from labfactory.store import Store
    with Store(path) as second:
        assert _counts(second.connection) == before


def _two_instrument_lab(uvvis_lab_dict):
    data = deepcopy(uvvis_lab_dict)
    data["instruments"].append({**deepcopy(data["instruments"][0]), "id": "uvvis-2", "name": "Backup spectrophotometer"})
    return data


def test_project_without_instrument_ids_records_all_lab_instruments(store, uvvis_lab_dict):
    from labfactory import memory_reuse
    data = _two_instrument_lab(uvvis_lab_dict)
    store.put_lab(lab_from_dict(data))
    project = investigations.register(store, "Vitamin study", lab_id=LAB)["id"]
    assert store.get_experiment(project)[0].instrument_ids == ()
    orders = WorkOrders(store)
    order = orders.create(project, "procedure", "Optical handling")
    orders.claim(order.id, "Author")
    assert orders.submit(order.id, "Author", {"steps": [{"text": "Record the reading.",
                                                          "citations": ["sop-cuvette"]}]}).passed
    orders.approve(order.id, "pi", 1)
    assert [row[0] for row in _basis(store, order.id)] == ["uvvis-1", "uvvis-2"]
    assert memory_reuse.warnings_for(store, order.id) == []
    data["instruments"][0]["firmware"] = "9.9.9"
    store.put_lab(lab_from_dict(data))
    warnings = memory_reuse.warnings_for(store, order.id)
    assert [(w["code"], w["instrument_id"]) for w in warnings] == [("instrument_changed", "uvvis-1")]


def test_correction_on_project_without_instrument_ids_links_lab_instruments(store, uvvis_lab_dict):
    store.put_lab(lab_from_dict(_two_instrument_lab(uvvis_lab_dict)))
    project = investigations.register(store, "Vitamin study", lab_id=LAB)["id"]
    orders = WorkOrders(store)
    order = orders.create(project, "procedure", "Optical handling")
    orders.claim(order.id, "Author")
    orders.submit(order.id, "Author", {"steps": [{"text": "Record the reading.", "citations": ["sop-cuvette"]}]})
    orders.reject(order.id, "pi", 1, "Blank first.")
    note = memory.node_id(LAB, "note", "rejection", f"{order.id}#1")
    assert {dst for dst, kind in _edges(store, note)} >= {memory.node_id(LAB, "instrument", "lab", i)
                                                         for i in ("uvvis-1", "uvvis-2")}


def test_app_on_project_without_instrument_ids_records_all_lab_instruments(store, uvvis_lab_dict):
    store.put_lab(lab_from_dict(_two_instrument_lab(uvvis_lab_dict)))
    project = investigations.register(store, "Vitamin study", lab_id=LAB)["id"]
    key = analysis_requests.create(store, "reviewer", {
        "request_id": str(uuid4()), "project": {"experiment_id": project},
        "objective": "Build an offline analysis app."}, analysis_requests.APP_PREFIX)["id"]
    analysis_requests.claim(store, key, "author")
    html = "<!doctype html><html><body><h1>Custom output</h1></body></html>"
    ready = {"turn": 1, "app": {"question": "", "summary": "Confirmed method.", "html": html}}
    assert analysis_requests.submit(store, key, "author", ready)["status"] == "ready"
    assert [row[0] for row in _basis(store, key)] == ["uvvis-1", "uvvis-2"]


def test_lab_without_instruments_warns_no_instruments(store, uvvis_lab_dict):
    from labfactory import memory_reuse
    data = {**deepcopy(uvvis_lab_dict), "id": "bare-lab", "instruments": []}
    store.put_lab(lab_from_dict(data))
    project = investigations.register(store, "Bare study", lab_id="bare-lab")["id"]
    orders = WorkOrders(store)
    order = orders.create(project, "procedure", "Optical handling")
    orders.claim(order.id, "Author")
    assert orders.submit(order.id, "Author", {"steps": [{"text": "Record the reading.",
                                                          "citations": ["sop-cuvette"]}]}).passed
    orders.approve(order.id, "pi", 1)
    assert memory_reuse.warnings_for(store, order.id) == [{
        "code": "no_instruments",
        "detail": "This lab lists no instruments, so lab memory cannot tell whether anything changed."}]


def test_app_without_lab_is_not_captured(store):
    from labfactory import memory_capture
    from labfactory.memory import LabMemoryError
    with store.transaction() as db:
        db.execute("INSERT INTO drift_requests (id, actor, request_digest, objective, contexts, status) "
                   "VALUES ('APP-nolab', 'r', 'd', 'Plot', '[{}]', 'ready')")
        memory_capture.on_app_ready(store, "APP-nolab")
    assert not store.connection.execute("SELECT 1 FROM memory_nodes").fetchone()
    with pytest.raises(LabMemoryError):
        memory_capture.resource_node(store, "APP-nolab")


def test_backfill_skips_rows_that_fail(orders, store, monkeypatch):
    from labfactory import memory_capture
    _history(store)

    def broken(*args):
        raise AttributeError("legacy row")
    monkeypatch.setattr(memory_capture, "on_release", broken)
    with _legacy_reopen(store) as reopened:
        counts = memory_capture.backfill(reopened)
        assert counts["releases"] == 0 and counts["skipped"] >= 1 and counts["runs"] == 1


def _drop_memory(store):
    path = store.connection.execute("PRAGMA database_list").fetchone()["file"]
    db = store.connection
    db.execute("PRAGMA foreign_keys = OFF")
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'memory_%'").fetchall():
        db.execute(f"DROP TABLE {name}")
    db.commit()
    return path


def test_a_hosted_request_creates_memory_tables_without_replaying_history(orders, store, monkeypatch):
    from labfactory.hosted_storage import run_store
    _history(store)
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", _drop_memory(store))
    nodes = run_store(lambda s: s.connection.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0], write=True)
    assert nodes == 0


def test_the_cli_backfills_a_hosted_database_once(orders, store, monkeypatch, capsys):
    from labfactory import memory_capture
    from labfactory.cli import main
    from labfactory.hosted_storage import run_store
    _history(store)
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", _drop_memory(store))
    run_store(lambda s: None, write=True)  # A request after deploy creates the empty tables.

    def broken(store, *args):
        with store.transaction():  # A failure inside a joined hosted transaction.
            raise AttributeError("legacy row")
    monkeypatch.setattr(memory_capture, "on_release", broken)
    assert main(["memory", "backfill", "--hosted"]) == 0
    counts = json.loads(capsys.readouterr().out)
    assert counts["skipped"] >= 1 and counts["runs"] == 1
    runs = "SELECT COUNT(*) FROM memory_nodes WHERE kind='run'"
    assert run_store(lambda s: s.connection.execute(runs).fetchone()[0]) == 1


def test_a_late_hosted_backfill_keeps_changes_made_after_a_release(tmp_path, monkeypatch, uvvis_lab_dict):
    import sqlite3
    from labfactory import memory_capture, memory_reuse
    from labfactory.hosted_storage import run_store
    from labfactory.store import Store
    path = str(tmp_path / "hosted.db")
    with Store(path) as store:
        store.put_lab(lab_from_dict(uvvis_lab_dict))
        a = investigations.register(store, "Vitamin study", lab_id=LAB)["id"]
        b = investigations.register(store, "Riboflavin study", lab_id=LAB)["id"]
        orders = WorkOrders(store)
        order = orders.create(a, "procedure", "Optical handling").id
        orders.claim(order, "Author")
        assert orders.submit(order, "Author", {"steps": [{"text": "Record the reading.",
                                                          "citations": ["sop-cuvette"]}]}).passed
        orders.approve(order, "Reviewer", 1)
        store.connection.execute("UPDATE events SET at='2026-11-01 09:00:00' WHERE event='approved'")
        _drop_memory(store)  # A database from before lab memory.
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", path)

    def portal_work(s):  # After the deploy and before the operator's backfill.
        memory.add_steward(s, LAB, "PI", "PI")
        memory.add_maintenance(s, LAB, "uvvis-1", "Tech", "Replaced the deuterium lamp.")
        calibration = memory.add_calibration(s, LAB, "uvvis-1", "Tech", {
            "performed_at": "2026-11-20", "performed_by": "Tech", "curve": {"slope": 1.0}})
        memory.promote(s, calibration["id"], "PI")
        s.connection.execute("UPDATE memory_nodes SET created_at='2026-11-30 10:00:00'")
        s.connection.execute("UPDATE memory_reviews SET at='2026-11-30 10:00:00'")
    run_store(portal_work, write=True)
    run_store(memory_capture.backfill, write=True)

    codes = {w["code"] for w in run_store(lambda s: memory_reuse.warnings_for(s, order))}
    assert codes and "no_release_basis" not in codes
    assert any("calibration" in code for code in codes) and any("maint" in code for code in codes), codes
    reuse = run_store(lambda s: [c["reuse"] for c in memory_reuse.cross_project_candidates(s, b) if c["id"] == order])
    assert reuse == ["needs_decision"]


def test_the_backfill_stops_when_its_transaction_ends(orders, store, monkeypatch):
    from labfactory import memory_capture
    from labfactory.store import TransactionLost
    _history(store)

    def lost(store, *args):
        store.connection.execute("ROLLBACK")  # As a dropped Turso session or a full disk would.
        raise RuntimeError("connection lost")
    monkeypatch.setattr(memory_capture, "on_release", lost)
    store.connection.execute("BEGIN")
    with pytest.raises(TransactionLost):
        memory_capture.backfill(store)
