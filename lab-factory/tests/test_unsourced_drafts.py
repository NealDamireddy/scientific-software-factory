"""Unsourced drafts: written from general knowledge only after source finding found nothing (tier 4)."""

import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from labfactory import first_draft, paper_review, source_drafter, worker
from labfactory.agent import AgentTools
from labfactory.artifacts import ARTIFACT_EXAMPLES, ArtifactError, parse_artifact
from labfactory.context import Document, canonical_digest, canonical_json, experiment_from_dict, lab_from_dict
from labfactory.hosted_storage import run_store
from labfactory.workorders import WorkOrderError, WorkOrders

READ = {"instrument_id": "uvvis-1", "command": "read_absorbance",
        "settings": [{"parameter": "wavelength", "value": 550, "unit": "nm"}]}
UNSOURCED = {"steps": [
    {"text": "Rinse the cuvette with the blank buffer. Assumes a standard glass cuvette.", "unsourced": True},
    {"text": "Read the absorbance of the sample at a typical visible wavelength.", "unsourced": True,
     "action": READ},
]}


def _unsourced_steps(context=None, feedback=None):
    return deepcopy(UNSOURCED)


@pytest.fixture
def question_only(uvvis_lab_dict):
    uvvis_lab_dict["documents"] = []
    return {"request_id": "q-1", "lab": uvvis_lab_dict, "experiment": {
        "id": "reference-scan", "lab_id": uvvis_lab_dict["id"], "title": "Reference scan",
        "goal": "Compare filter transmittance across batches.", "instrument_ids": ["uvvis-1"], "documents": []}}


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "local.sqlite"))


def _set_tier(store, order_id, tier):
    """What sourcing._advance writes when it hands the job to authoring."""
    store.connection.execute("UPDATE procedure_author_jobs SET stage='authoring', source_tier=? "
                             "WHERE work_order_id=?", (tier, order_id))
    if tier == 4:
        store.connection.execute("UPDATE procedure_decision_evidence SET input_kind='unsourced' "
                                 "WHERE work_order_id=?", (order_id,))


def _draft(question_only, tier):
    order_id = run_store(lambda s: first_draft.start(s, "Reviewer", question_only), write=True)["order"]["id"]
    run_store(lambda s: _set_tier(s, order_id, tier), write=True)
    return order_id


def test_unsourced_step_parses_and_round_trips():
    procedure = parse_artifact("procedure", UNSOURCED)
    assert [step.unsourced for step in procedure.steps] == [True, True]
    assert all(step.citations == () and step.evidence == () for step in procedure.steps)
    stored = json.loads(canonical_json(UNSOURCED))
    assert parse_artifact("procedure", stored) == procedure and canonical_digest(stored) == canonical_digest(UNSOURCED)
    # A sourced artifact keeps its digest: the flag is never added when it is false.
    sourced = deepcopy(ARTIFACT_EXAMPLES["procedure"])
    before = canonical_digest(sourced)
    assert not any(step.unsourced for step in parse_artifact("procedure", sourced).steps)
    assert "unsourced" not in canonical_json(sourced) and canonical_digest(sourced) == before
    with pytest.raises(ArtifactError, match="unsourced must be a boolean"):
        parse_artifact("procedure", {"steps": [{"text": "Read.", "unsourced": "yes"}]})


def test_mixed_draft_is_rejected():
    mixed = {"steps": [UNSOURCED["steps"][0], ARTIFACT_EXAMPLES["procedure"]["steps"][0]]}
    with pytest.raises(ArtifactError, match="a draft cannot mix sourced and unsourced steps"):
        parse_artifact("procedure", mixed)


@pytest.mark.parametrize("extra", [
    {"citations": ["sop-cuvette"]},
    {"evidence": [{"document": "sop-cuvette", "passage": 1, "quote": "Rinse"}]},
])
def test_unsourced_with_evidence_is_rejected(extra):
    with pytest.raises(ArtifactError, match="an unsourced step cannot carry evidence"):
        parse_artifact("procedure", {"steps": [{**UNSOURCED["steps"][0], **extra}]})


def _failed_unsourced_check(result):
    assert result["passed"] is False and result["status"] == "in_progress"
    failing = [r for r in result["results"] if not r["passed"]]
    assert {"name": "unsourced steps", "passed": False,
            "detail": "Unsourced steps are allowed only after source finding found nothing."} in failing


def test_unsourced_artifact_fails_on_ordinary_order(store, uvvis_lab_dict, b12_experiment_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    store.put_experiment(experiment_from_dict(b12_experiment_dict))
    order = WorkOrders(store).create("b12-vial-a", "procedure", "Read vial A")
    agent = AgentTools(store)
    agent.claim_work_order(order.id, "codex")
    _failed_unsourced_check(agent.submit_artifact(order.id, "codex", deepcopy(UNSOURCED)))


@pytest.mark.sourcing
def test_unsourced_artifact_fails_on_a_tier2_draft(local, question_only):
    order_id = _draft(question_only, 2)
    result = run_store(lambda s: AgentTools(s).submit_artifact(order_id, source_drafter.WORKER, deepcopy(UNSOURCED)),
                       write=True)
    _failed_unsourced_check(result)


@pytest.mark.sourcing
def test_unsourced_draft_reaches_review_at_tier4(local, question_only, monkeypatch, finish_drafts):
    calls = []
    def author(context, feedback=None):
        calls.append(context)
        return _unsourced_steps()
    monkeypatch.setattr(source_drafter, "generate_unsourced", author)
    monkeypatch.setattr(source_drafter, "generate", lambda *_: pytest.fail("the sourced author was called"))
    order_id = _draft(question_only, 4)
    assert finish_drafts(run_store, raise_errors=True) == [order_id]
    assert len(calls) == 1 and "briefing" not in calls[0]
    final = run_store(lambda s: first_draft.detail(s, order_id))
    assert final["state"] == "in_review" and final["input_kind"] == "unsourced" and final["source_tier"] == 4
    results = final["submission"]["results"]
    assert results and all(r["passed"] for r in results)
    unsourced = [r for r in results if r["name"].endswith(": unsourced")]
    assert [r["name"] for r in unsourced] == ["step 1: unsourced", "step 2: unsourced"]
    assert all(r["detail"] == "No source found. A reviewer must confirm this step." for r in unsourced)
    assert {"name": "decision review", "passed": True,
            "detail": "No sources: reviewer sign-off required."} in results


@pytest.mark.sourcing
def test_unsourced_draft_keeps_instrument_checks(local, question_only, monkeypatch, finish_drafts):
    feedback_seen = []
    def author(context, feedback=None):
        feedback_seen.append(feedback)
        draft = _unsourced_steps()
        draft["steps"][1]["action"]["command"] = "read_everything"
        return draft
    monkeypatch.setattr(source_drafter, "generate_unsourced", author)
    order_id = _draft(question_only, 4)
    with pytest.raises(source_drafter.DraftUnavailable):
        finish_drafts(run_store, raise_errors=True)
    assert len(feedback_seen) == 3 and feedback_seen[0] is None
    assert "unknown command read_everything on uvvis-1" in "; ".join(feedback_seen[-1]["failures"])
    assert run_store(lambda s: WorkOrders(s).submission(order_id)) is None


@pytest.mark.sourcing
def test_unsourced_draft_needs_an_action_for_assigned_instruments(local, question_only, monkeypatch):
    order_id = _draft(question_only, 4)
    job = run_store(lambda s: source_drafter.claim(s, order_id), write=True)
    assert job["source_tier"] == 4
    no_action = {"steps": [UNSOURCED["steps"][0]]}
    outcome = {"candidate": no_action, "plan": [], "input_kind": "unsourced", "decision_report": None,
               "paper_report": None, "corrections": []}
    with pytest.raises(WorkOrderError, match="Use a registered action for the assigned instrument"):
        run_store(lambda s: source_drafter.commit(s, order_id, job["token"], outcome), write=True)


@pytest.mark.sourcing
def test_commit_refuses_unsourced_kind_or_steps_below_tier4(local, question_only):
    order_id = _draft(question_only, 2)
    job = run_store(lambda s: source_drafter.claim(s, order_id), write=True)
    outcome = {"candidate": deepcopy(UNSOURCED), "plan": [], "input_kind": "unsourced", "decision_report": None,
               "paper_report": None, "corrections": []}
    with pytest.raises(WorkOrderError, match="only after source finding found nothing"):
        run_store(lambda s: source_drafter.commit(s, order_id, job["token"], outcome), write=True)
    question = {**outcome, "candidate": {"needs_input": "Which filter batches?"}}
    with pytest.raises(WorkOrderError, match="only after source finding found nothing"):
        run_store(lambda s: source_drafter.commit(s, order_id, job["token"], question), write=True)
    assert run_store(lambda s: WorkOrders(s).submission(order_id)) is None


@pytest.mark.sourcing
def test_commit_at_tier4_refuses_a_sourced_draft_or_another_kind(local, question_only):
    order_id = _draft(question_only, 4)
    job = run_store(lambda s: source_drafter.claim(s, order_id), write=True)
    def commit(candidate, kind):
        outcome = {"candidate": candidate, "plan": [], "input_kind": kind, "decision_report": None,
                   "paper_report": None, "corrections": []}
        return run_store(lambda s: source_drafter.commit(s, order_id, job["token"], outcome), write=True)
    with pytest.raises(WorkOrderError, match="mark every step unsourced"):
        commit(deepcopy(UNSOURCED), None)
    sourced = {"steps": [{"text": "Read the sample.", "citations": ["note"], "action": READ}]}
    with pytest.raises(WorkOrderError, match="mark every step unsourced"):
        commit(sourced, "unsourced")
    assert run_store(lambda s: WorkOrders(s).submission(order_id)) is None


@pytest.mark.sourcing
def test_commit_at_tier4_stores_no_plan_or_reviews_the_worker_sent(local, question_only):
    order_id = _draft(question_only, 4)
    job = run_store(lambda s: source_drafter.claim(s, order_id), write=True)
    outcome = {"candidate": deepcopy(UNSOURCED), "plan": [{"step": 1, "evidence": "invented"}],
               "input_kind": "unsourced", "decision_report": {"verdict": "invented"},
               "paper_report": {"paper": "invented"}, "corrections": [{"step": 1}]}
    result = run_store(lambda s: source_drafter.commit(s, order_id, job["token"], outcome), write=True)
    assert result["state"] == "in_review" and result["decision_evidence"] == []

    def stored(store):
        evidence = store.connection.execute("SELECT plan, review FROM procedure_decision_evidence "
                                            "WHERE work_order_id=?", (order_id,)).fetchone()
        papers = store.connection.execute("SELECT COUNT(*) FROM procedure_paper_reviews WHERE work_order_id=?",
                                          (order_id,)).fetchone()[0]
        return json.loads(evidence["plan"]), evidence["review"], papers
    assert run_store(stored) == ([], None, 0)


@pytest.mark.sourcing
def test_direct_submit_at_tier4_needs_the_committed_draft(local, question_only):
    """An unsourced artifact counts only when it is the one submit_procedure_draft recorded."""
    order_id = _draft(question_only, 4)
    result = run_store(lambda s: AgentTools(s).submit_artifact(order_id, source_drafter.WORKER, deepcopy(UNSOURCED)),
                       write=True)
    assert result["passed"] is False
    assert {"name": "decision review", "passed": False,
            "detail": "This draft requires a matching decision review."} in result["results"]


@pytest.mark.sourcing
def test_paper_review_does_not_apply_to_an_unsourced_draft(local, question_only):
    """A paper pinned to the lab itself cannot be attributed by an unsourced draft."""
    order_id = _draft(question_only, 4)
    paper = Document("paper-1", "paper", "A paper", "Journal", "Text.")
    lab = replace(lab_from_dict(question_only["lab"]), documents=(paper,))
    exp = experiment_from_dict(question_only["experiment"], allow_unassigned=True)
    def saved(artifact):
        procedure = parse_artifact("procedure", artifact)
        return run_store(lambda s: paper_review.saved_checks(s, order_id, artifact, procedure, lab, exp))
    assert saved(UNSOURCED) == []
    sourced = {"steps": [{"text": "Read.", "citations": ["paper-1"]}]}
    assert [r.passed for r in saved(sourced)] == [False]


class Session:
    """Answers the worker's MCP calls through AgentTools, one request per call."""

    async def call_tool(self, name, args):
        result = run_store(lambda s: getattr(AgentTools(s), name)(**args), write=True)
        return SimpleNamespace(isError=False, content=[SimpleNamespace(text=json.dumps(result))])


@pytest.mark.sourcing
def test_worker_authors_unsourced_at_tier4(local, question_only, monkeypatch):
    monkeypatch.setattr(source_drafter, "generate_unsourced", _unsourced_steps)
    monkeypatch.setattr(source_drafter, "author", lambda *_: pytest.fail("the sourced author was called"))
    order_id = _draft(question_only, 4)
    assert asyncio.run(worker.draft_step(Session(), "Bench worker")) == "submitted"
    assert run_store(lambda s: first_draft.detail(s, order_id))["state"] == "in_review"
