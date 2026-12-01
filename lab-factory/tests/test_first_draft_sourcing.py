"""Intake queues source finding when a question has no method text."""

import pytest

from labfactory import first_draft, library, source_drafter, workers
from labfactory.workorders import WorkOrders


@pytest.fixture
def question_only(uvvis_lab_dict):
    """A researcher's question whose experiment has no attached document text."""
    uvvis_lab_dict["documents"] = []
    return {"request_id": "q-1", "lab": uvvis_lab_dict, "experiment": {
        "id": "reference-scan", "lab_id": uvvis_lab_dict["id"], "title": "Reference scan",
        "goal": "Compare filter transmittance across batches.", "instrument_ids": ["uvvis-1"], "documents": []}}


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "local.sqlite"))


@pytest.mark.sourcing
def test_no_documents_queues_sourcing_when_local(store, local, question_only):
    result = first_draft.start(store, "Reviewer", question_only)
    assert result["state"] == "finding_sources" and result["question"] is None
    assert result["author"]["stage"] == "sourcing"
    assert result["worker_connected"] is workers.any_active(store)
    assert result["attached_sources"] == [] and result["source_tier"] is None
    assert first_draft.catalog(store)["drafts"][0]["status"] == "finding_sources"


def test_no_documents_keeps_question_when_sourcing_off(store, local, monkeypatch, question_only):
    monkeypatch.setenv("LABFACTORY_SOURCING", "0")
    result = first_draft.start(store, "Reviewer", question_only)
    assert result["state"] == "needs_input"
    assert result["question"].startswith("Which method should be followed")


@pytest.mark.sourcing
def test_documents_present_skips_sourcing(store, local, question_only):
    question_only["experiment"]["documents"] = [{
        "id": "scan-sop", "title": "Reference card scan", "source": "Training manual", "kind": "sop",
        "text": "1. Inspect the reference card.\n2. Read absorbance at 550 nm."}]
    result = first_draft.start(store, "Reviewer", question_only)
    assert result["state"] != "finding_sources"
    assert result["author"] is None or result["author"]["stage"] == "authoring"


@pytest.mark.sourcing
def test_detail_lists_attached_sources_after_submit(store, local, question_only):
    order_id = first_draft.start(store, "Reviewer", question_only)["order"]["id"]
    lab_id = question_only["lab"]["id"]
    fetched = library.add_fetched(store, "W", lab_id=lab_id, kind="paper", title="Filter method",
                                  origin="https://fakedb.example/A1", connector="fakedb", licence="CC BY",
                                  retrieved_at="2026-12-01T00:00:00Z", text="Read each filter at 520 nm.")
    own = library.add(store, "Reviewer", "Researcher note.", title="My note", lab_id=lab_id)
    library.pin(store, order_id, [own, fetched])
    store.connection.execute("UPDATE procedure_author_jobs SET stage='authoring', source_tier=2 "
                             "WHERE work_order_id=?", (order_id,))
    result = first_draft.detail(store, order_id)
    assert result["state"] == "drafting" and result["source_tier"] == 2
    assert result["attached_sources"] == [{"title": "Filter method", "origin": "https://fakedb.example/A1",
                                           "connector": "fakedb", "licence": "CC BY"}]
