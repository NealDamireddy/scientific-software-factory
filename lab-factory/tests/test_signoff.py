"""Per-step reviewer sign-off for unsourced drafts, release provenance in lab memory, and attaching a source."""

from copy import deepcopy

import pytest
from starlette.testclient import TestClient

from labfactory import first_draft, memory_capture, memory_read, method_sources, source_drafter, sourcing
from labfactory.artifacts import ARTIFACT_EXAMPLES, render_artifact
from labfactory.cli import main
from labfactory.hosted import application
from labfactory.hosted_storage import run_store
from labfactory.method_sources import Candidate
from labfactory.workorders import WorkOrderError, WorkOrders

RULE = "Confirm every unsourced step before approving."
READ = {"instrument_id": "uvvis-1", "command": "read_absorbance",
        "settings": [{"parameter": "wavelength", "value": 550, "unit": "nm"}]}
UNSOURCED = {"steps": [
    {"text": "Rinse the cuvette with the blank buffer. Assumes a standard glass cuvette.", "unsourced": True},
    {"text": "Read the absorbance of the sample at a typical visible wavelength.", "unsourced": True,
     "action": READ},
]}
SOURCE = {"request_id": "src-1", "title": "Filter method", "text": "1. Read each filter at 550 nm."}


@pytest.fixture
def question_only(uvvis_lab_dict):
    uvvis_lab_dict["documents"] = []
    return {"request_id": "q-1", "lab": uvvis_lab_dict, "experiment": {
        "id": "reference-scan", "lab_id": uvvis_lab_dict["id"], "title": "Reference scan",
        "goal": "Compare filter transmittance across batches.", "instrument_ids": ["uvvis-1"], "documents": []}}


@pytest.fixture
def method_intake(uvvis_lab_dict):
    """An intake the rule-based drafter turns straight into a sourced draft in review."""
    return {"request_id": "probe-1", "lab": uvvis_lab_dict, "experiment": {
        "id": "reference-scan", "lab_id": uvvis_lab_dict["id"], "title": "Reference scan",
        "goal": "Inspect the reference card and read its absorbance.",
        "instrument_ids": ["uvvis-1"], "documents": [{"id": "scan-sop", "title": "Reference card scan",
        "source": "Training manual §2", "kind": "sop",
        "text": "1. Inspect the reference card.\n2. Read absorbance at 550 nm.\n3. Log the displayed reading."}]}}


@pytest.fixture
def local(tmp_path, monkeypatch):
    path = tmp_path / "local.sqlite"
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(path))
    monkeypatch.delenv("LABFACTORY_SOURCING", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    return path


@pytest.fixture
def unsourced(local, question_only, monkeypatch, finish_drafts):
    """A tier-4 draft in review: source finding found nothing and every step is unsourced."""
    monkeypatch.setattr(source_drafter, "generate_unsourced", lambda context, feedback=None: deepcopy(UNSOURCED))
    order_id = run_store(lambda s: first_draft.start(s, "Reviewer", question_only), write=True)["order"]["id"]

    def set_tier(store):
        store.connection.execute("UPDATE procedure_author_jobs SET stage='authoring', source_tier=4 "
                                 "WHERE work_order_id=?", (order_id,))
        store.connection.execute("UPDATE procedure_decision_evidence SET input_kind='unsourced' "
                                 "WHERE work_order_id=?", (order_id,))
    run_store(set_tier, write=True)
    assert finish_drafts(run_store, raise_errors=True) == [order_id]
    assert run_store(lambda s: first_draft.detail(s, order_id))["state"] == "in_review"
    return order_id


@pytest.fixture
def client(local, monkeypatch):
    monkeypatch.setenv("LABFACTORY_PUBLIC_REVIEW", "1")
    monkeypatch.setenv("LABFACTORY_AGENTS", "{}")
    with TestClient(application, base_url="http://localhost", headers={"Origin": "http://localhost"}) as client:
        yield client


def _approve(order_id, signoffs):
    return run_store(lambda s: WorkOrders(s).approve(order_id, "Ada", 1, signoffs), write=True)


def _signoffs(order_id):
    return run_store(lambda s: [dict(r) for r in s.connection.execute(
        "SELECT submission, artifact_digest, step, reviewer, note FROM step_signoffs WHERE work_order_id=? "
        "ORDER BY step", (order_id,))])


def _provenance(order_id):
    return run_store(lambda s: [tuple(r) for r in s.connection.execute(
        "SELECT resource_id, submission, provenance FROM memory_release_provenance WHERE resource_id=?",
        (order_id,))])


def _status(order_id):
    return run_store(lambda s: WorkOrders(s).get(order_id).status)


@pytest.mark.sourcing
@pytest.mark.parametrize("signoffs", [None, [], [{"step": 1}], [{"step": 2, "note": "Checked."}],
                                      [{"step": 1}, {"step": 2}, {"step": 3}], [{"step": 0}, {"step": 1}]])
def test_approve_unsourced_requires_every_step(unsourced, signoffs):
    with pytest.raises(WorkOrderError, match=RULE):
        _approve(unsourced, signoffs)
    assert _status(unsourced) == "in_review" and _signoffs(unsourced) == [] and _provenance(unsourced) == []


@pytest.mark.sourcing
@pytest.mark.parametrize("signoffs", [[{"step": 1}, {"step": 1}], [{"step": 1}, {"step": 2}, {"step": 2}]])
def test_approve_unsourced_rejects_duplicate_step(unsourced, signoffs):
    with pytest.raises(WorkOrderError, match=RULE):
        _approve(unsourced, signoffs)
    assert _status(unsourced) == "in_review" and _signoffs(unsourced) == []


@pytest.mark.sourcing
@pytest.mark.parametrize("signoffs, problem", [
    ("1,2", RULE),
    ([1, 2], "Each sign-off names a step number and an optional note."),
    ([{"step": "1"}, {"step": 2}], "Each sign-off names a step number and an optional note."),
    ([{"step": True}, {"step": 2}], "Each sign-off names a step number and an optional note."),
    ([{"step": 1, "by": "Ada"}, {"step": 2}], "Each sign-off names a step number and an optional note."),
    ([{"step": 1, "note": "x" * 501}, {"step": 2}], "printable text of at most 500 characters"),
    ([{"step": 1, "note": "line\nbreak"}, {"step": 2}], "printable text of at most 500 characters"),
    ([{"step": 1, "note": 5}, {"step": 2}], "printable text of at most 500 characters"),
])
def test_approve_unsourced_rejects_malformed_signoffs(unsourced, signoffs, problem):
    with pytest.raises(WorkOrderError, match=problem):
        _approve(unsourced, signoffs)
    assert _status(unsourced) == "in_review" and _signoffs(unsourced) == []


@pytest.mark.sourcing
def test_approve_unsourced_records_signoffs(unsourced):
    digest = run_store(lambda s: WorkOrders(s).submission(unsourced, 1).artifact_digest)
    order = _approve(unsourced, [{"step": 2}, {"step": 1, "note": "x" * 500}])
    assert order.status == "released" and order.released_submission == 1
    assert _signoffs(unsourced) == [
        {"submission": 1, "artifact_digest": digest, "step": 1, "reviewer": "Ada", "note": "x" * 500},
        {"submission": 1, "artifact_digest": digest, "step": 2, "reviewer": "Ada", "note": None}]


def test_signoffs_on_sourced_draft_rejected(store, method_intake):
    order_id = first_draft.start(store, "Reviewer", method_intake)["order"]["id"]
    orders = WorkOrders(store)
    with pytest.raises(WorkOrderError, match="This submission has no unsourced steps to sign off."):
        orders.approve(order_id, "Ada", 1, [{"step": 1}, {"step": 2}, {"step": 3}])
    assert orders.get(order_id).status == "in_review"
    assert orders.approve(order_id, "Ada", 1, []).status == "released"
    assert store.connection.execute("SELECT COUNT(*) FROM step_signoffs").fetchone()[0] == 0


@pytest.mark.sourcing
def test_release_records_reviewer_signed_provenance(unsourced):
    _approve(unsourced, [{"step": 1}, {"step": 2}])
    assert _provenance(unsourced) == [(unsourced, 1, "reviewer_signed")]

    def detail(store):
        return memory_read.node_detail(store, memory_capture.resource_node(store, unsourced))
    assert run_store(detail)["provenance"] == "reviewer_signed"

    run_store(lambda s: s.connection.execute("DELETE FROM memory_release_provenance"), write=True)
    counts = run_store(memory_capture.backfill, write=True)
    assert counts["releases"] == 1 and counts["skipped"] == 0
    assert _provenance(unsourced) == [(unsourced, 1, "reviewer_signed")]


def test_release_of_sourced_draft_records_sourced_provenance(store, method_intake):
    order_id = first_draft.start(store, "Reviewer", method_intake)["order"]["id"]
    WorkOrders(store).approve(order_id, "Ada", 1)
    rows = store.connection.execute("SELECT provenance FROM memory_release_provenance WHERE resource_id=?",
                                    (order_id,)).fetchall()
    assert [r[0] for r in rows] == ["sourced"]
    node = memory_capture.resource_node(store, order_id)
    assert memory_read.node_detail(store, node)["provenance"] == "sourced"


@pytest.mark.sourcing
def test_attach_source_while_finding_sources(local, question_only):
    order_id = run_store(lambda s: first_draft.start(s, "Reviewer", question_only), write=True)["order"]["id"]
    result = run_store(lambda s: first_draft.attach_source(s, "Reviewer", order_id, dict(SOURCE)), write=True)
    successor = result["order"]["id"]
    assert successor != order_id and result["previous_order"] == order_id
    assert result["state"] == "drafting" and result["author"]["stage"] == "authoring"
    assert result["source_tier"] is None
    assert [d["title"] for d in result["documents"]] == ["Filter method"]
    assert run_store(lambda s: first_draft.detail(s, order_id))["state"] == "superseded"
    # The same request returns the same successor.
    again = run_store(lambda s: first_draft.attach_source(s, "Reviewer", order_id, dict(SOURCE)), write=True)
    assert again["order"]["id"] == successor
    # The original sourcing job stays (claims and decision evidence reference it), but is never leased again.
    assert run_store(lambda s: tuple(s.connection.execute(
        "SELECT stage, token FROM procedure_author_jobs WHERE work_order_id=?", (order_id,)).fetchone())) == (
        "sourcing", None)
    assert run_store(source_drafter.next_job) == successor
    assert run_store(lambda s: source_drafter.next_job(s, (successor,))) is None
    assert run_store(lambda s: source_drafter.claim(s, order_id, worker="W"), write=True) is None


@pytest.mark.sourcing
def test_superseded_sourcing_lease_cannot_submit(local, question_only, monkeypatch):
    hit = Candidate(connector="fakedb", candidate_id="A1", title="Method A1", url="https://fakedb.example/A1",
                    snippet="", licence="CC BY", venue=None, year=None, full_text=True)
    connector = type("FakeDB", (), {"NAME": "fakedb", "search": staticmethod(lambda client, query: [hit]),
                                    "fetch": staticmethod(lambda client, cid: pytest.fail("fetched"))})
    monkeypatch.setattr(method_sources, "enabled", lambda: [connector])
    order_id = run_store(lambda s: first_draft.start(s, "Reviewer", question_only), write=True)["order"]["id"]
    job = run_store(lambda s: source_drafter.claim(s, worker="W"), write=True)
    assert job["work_order_id"] == order_id and job["stage"] == "sourcing"
    assert "candidates" in sourcing.search(run_store, "W", order_id, job["token"], 2, queries=["filters"])
    run_store(lambda s: first_draft.attach_source(s, "Reviewer", order_id, dict(SOURCE)), write=True)
    assert sourcing.submit(run_store, "W", order_id, job["token"], 2, ["A1"]) == {"error": sourcing.NOT_HELD}
    assert sourcing.search(run_store, "W", order_id, job["token"], 2, queries=["filters"]) == {
        "error": sourcing.NOT_HELD}


@pytest.mark.sourcing
def test_attach_source_replaces_unsourced_review(unsourced):
    result = run_store(lambda s: first_draft.attach_source(s, "Reviewer", unsourced, dict(SOURCE)), write=True)
    assert result["state"] == "drafting" and result["previous_order"] == unsourced
    assert result["source_tier"] is None and result["author"]["stage"] == "authoring"
    assert run_store(lambda s: first_draft.detail(s, unsourced))["state"] == "superseded"
    with pytest.raises(WorkOrderError, match="Continue drafting on"):
        _approve(unsourced, [{"step": 1}, {"step": 2}])


def test_attach_source_refused_on_sourced_review(store, method_intake):
    order_id = first_draft.start(store, "Reviewer", method_intake)["order"]["id"]
    assert first_draft.detail(store, order_id)["state"] == "in_review"
    with pytest.raises(WorkOrderError, match="This draft is not waiting for a source."):
        first_draft.attach_source(store, "Reviewer", order_id, dict(SOURCE))
    assert first_draft.detail(store, order_id)["next_order"] is None


def test_attach_source_refused_while_a_question_is_pending(store, question_only):
    order_id = first_draft.start(store, "Reviewer", question_only)["order"]["id"]
    assert first_draft.detail(store, order_id)["state"] == "needs_input"
    with pytest.raises(WorkOrderError, match="This draft is not waiting for a source."):
        first_draft.attach_source(store, "Reviewer", order_id, dict(SOURCE))


@pytest.mark.sourcing
def test_decide_route_accepts_signoffs(unsourced, client):
    path = f"/api/orders/{unsourced}/approve"
    refused = client.post(path, json={"submission": 1})
    assert refused.status_code == 409 and refused.json()["error"] == RULE
    assert client.post(path, json={"submission": 1, "signoffs": [], "extra": 1}).status_code == 400
    response = client.post(path, json={"submission": 1, "signoffs": [{"step": 1, "note": "Checked."}, {"step": 2}]})
    assert response.status_code == 200 and response.json() == {"id": unsourced, "status": "released"}
    assert [(r["step"], r["reviewer"], r["note"]) for r in _signoffs(unsourced)] == [
        (1, "Public reviewer", "Checked."), (2, "Public reviewer", None)]


@pytest.mark.sourcing
def test_sources_route_attaches_and_queues_drafting(local, question_only, client):
    order_id = client.post("/api/procedure-drafts", json=question_only).json()["order"]["id"]
    response = client.post(f"/api/procedure-drafts/{order_id}/sources", json=SOURCE)
    assert response.status_code == 202
    body = response.json()
    assert body["state"] == "drafting" and body["previous_order"] == order_id
    refused = client.post(f"/api/procedure-drafts/{order_id}/sources", json={**SOURCE, "request_id": "src-2"})
    assert refused.status_code == 409 and refused.json()["error"] == "This draft is not waiting for a source."


@pytest.mark.sourcing
def test_cli_approve_takes_signoffs(unsourced, local, capsys):
    def cli(*args):
        return main(["--db", str(local), "wo", "approve", unsourced, "--submission", "1", "--by", "Ada", *args])
    assert cli("--signoff", "1") == 1
    assert RULE in capsys.readouterr().err
    assert cli("--signoff", "one", "--signoff", "2") == 1
    assert "--signoff takes STEP[:NOTE]" in capsys.readouterr().err
    assert cli("--signoff", "1:Checked: glass cuvette", "--signoff", "2") == 0
    assert f"{unsourced} released: submission 1 by Ada" in capsys.readouterr().out
    assert [(r["step"], r["note"]) for r in _signoffs(unsourced)] == [(1, "Checked: glass cuvette"), (2, None)]


def test_rendering_marks_unsourced_steps():
    rendered = render_artifact("procedure", deepcopy(UNSOURCED))
    assert rendered.startswith("Step 1 [unsourced: needs reviewer sign-off]\n")
    assert "\n\nStep 2 [unsourced: needs reviewer sign-off]\n  On uvvis-1: read_absorbance" in rendered
    assert "unsourced" not in render_artifact("procedure", deepcopy(ARTIFACT_EXAMPLES["procedure"]))
