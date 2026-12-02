from dataclasses import replace
import json
import os
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from labfactory import decision_evidence, paper_review, source_drafter, sourcing, workers
from labfactory.context import Document
from labfactory.hosted import application
from labfactory.hosted_auth import password_hash, token_digest
from labfactory.hosted_storage import run_store
from labfactory.procedure_drafts import passages
from labfactory.store import Store

FIXTURES = Path(__file__).parent / "fixtures" / "procedure_drafts"
PATH = "/api/procedure-drafts"


def _input(name):
    return json.loads((FIXTURES / (name + ".json")).read_text())


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "queued.sqlite"))
    monkeypatch.setenv("LABFACTORY_PUBLIC_REVIEW", "1")
    monkeypatch.setenv("LABFACTORY_AGENTS", "{}")
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)

    def prepare(lab, exp, context, timeout):
        refs = [{"document": p["document"], "passage": p["passage"], "quote": p["text"]}
                for p in passages(lab, exp)]
        return [{"index": 1, "search": "study design", "finding": "Use the supplied study design.",
                 "status": "resolved", "question": "", "goal_quote": "", "hits": [], "evidence": refs}]
    monkeypatch.setattr(decision_evidence, "prepare", prepare)
    monkeypatch.setattr(decision_evidence, "review", lambda *_: [
        {"index": 1, "steps": [1], "passed": True, "reason": "Implements the study decision."}])
    with TestClient(application, base_url="http://localhost", headers={"Origin": "http://localhost"}) as client:
        yield client


def require_a_session(monkeypatch):
    monkeypatch.delenv("LABFACTORY_PUBLIC_REVIEW")
    monkeypatch.setenv("LABFACTORY_SESSION_KEY", "test-session-secret-with-at-least-32-characters")
    monkeypatch.setenv("LABFACTORY_AGENTS", json.dumps({"worker": token_digest("disposable test worker token")}))
    monkeypatch.setenv("LABFACTORY_REVIEWERS", json.dumps({"Ada": password_hash("disposable test reviewer password")}))


def forbid_model(monkeypatch):
    """Fail the test if anything from here on reaches the model."""
    def forbidden(*_, **__):
        raise AssertionError("A web request must not call the model.")
    monkeypatch.setattr(source_drafter, "generate", forbidden)
    for module in (source_drafter, decision_evidence, paper_review):
        monkeypatch.setattr(module, "run_worker", forbidden)


def _asks(context, feedback=None):
    return {"needs_input": "Which discovery population?"}


def _start(api, name="exoplanets"):
    response = api.post(PATH, json=_input(name))
    assert response.status_code == 202
    return response.json()


def test_start_returns_at_once_with_a_queued_draft(api, monkeypatch):
    forbid_model(monkeypatch)
    response = api.post(PATH, json=_input("exoplanets"))
    assert response.status_code == 202
    draft = response.json()
    assert draft["state"] == "drafting" and draft["submission"] is None
    assert draft["author"] == {"state": "queued", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}


def test_investigation_returns_at_once(api, monkeypatch):
    forbid_model(monkeypatch)
    project = api.post("/api/research-projects", json={"title": "Notes archive"}).raise_for_status().json()
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        experiment, _ = store.get_experiment(project["id"])
        notes = Document("notes-1", "note", "Own notes", "me", "Some prose that is not a method.")
        store.put_experiment(replace(experiment, documents=(notes,)), allow_unassigned=True)
    body = {"project_id": project["id"], "objective": "Check wavelength accuracy",
            "choices": {"kind": "procedure"}, "request_id": "00000000-0000-4000-8000-000000000010"}
    response = api.post("/api/investigations", json=body)
    assert response.status_code == 200
    procedure, = [r for r in response.json()["resources"] if r["kind"] == "procedure"]
    assert procedure["status"] == "drafting" and not procedure["reused"]
    assert run_store(lambda s: source_drafter.job_state(s, procedure["id"])) == {
        "state": "queued", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}


def test_worker_completion_is_visible_on_the_next_read(api, monkeypatch, finish_drafts):
    monkeypatch.setattr(source_drafter, "generate", _asks)
    order_id = _start(api)["order"]["id"]
    assert api.get(f"{PATH}/{order_id}").json()["state"] == "drafting"
    assert finish_drafts(run_store) == [order_id]
    final = api.get(f"{PATH}/{order_id}").json()
    assert final["state"] == "needs_input" and final["question"] == "Which discovery population?"
    assert final["author"] is None
    assert finish_drafts(run_store) == []


@pytest.mark.usefixtures("no_spacing")
def test_detail_reports_queue_state(api):
    order_id = _start(api)["order"]["id"]
    read = lambda: api.get(f"{PATH}/{order_id}").json()["author"]
    assert read() == {"state": "queued", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    job = run_store(lambda s: source_drafter.claim(s, order_id), write=True)
    assert read()["state"] == "running"
    for attempt in range(source_drafter.MAX_ATTEMPTS):
        token = job["token"] if attempt == 0 else run_store(
            lambda s: source_drafter.claim(s, order_id), write=True)["token"]
        run_store(lambda s: source_drafter.fail(s, order_id, token, "the model timed out"), write=True)
    assert read() == {"state": "failed", "stage": "authoring", "attempts": 3, "error": "the model timed out", "retry_in": 0}
    assert api.get(f"{PATH}/{order_id}").json()["state"] == "drafting"


def _fail_to_the_limit(order_id):  # callers use the no_spacing fixture
    for _ in range(source_drafter.MAX_ATTEMPTS):
        token = run_store(lambda s: source_drafter.claim(s, order_id), write=True)["token"]
        run_store(lambda s: source_drafter.fail(s, order_id, token, "boom"), write=True)


@pytest.mark.usefixtures("no_spacing")
def test_retry_resets_a_failed_draft(api, monkeypatch):
    order_id = _start(api)["order"]["id"]
    retry = lambda target: api.post(f"{PATH}/{target}/retry", json={})
    assert retry(order_id).status_code == 409
    _fail_to_the_limit(order_id)
    response = retry(order_id)
    assert response.status_code == 200
    assert response.json()["state"] == "drafting"
    assert response.json()["author"] == {"state": "queued", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    response = retry(order_id)
    assert response.status_code == 409 and response.json()["error"] == "This draft has not failed."
    # A deterministic order has no author job; an unknown order is unknown.
    plain = {"request_id": "plain", "lab": {"id": "archive", "name": "Archive", "instruments": [], "documents": []},
             "experiment": {"id": "trace", "lab_id": "archive", "title": "Trace", "goal": "Compare archived traces.",
                            "instrument_ids": [], "documents": []}}
    deterministic = api.post(PATH, json=plain)
    assert deterministic.status_code == 201 and deterministic.json()["author"] is None
    assert retry(deterministic.json()["order"]["id"]).status_code == 404
    assert retry("missing").status_code == 404
    assert api.post(f"{PATH}/{order_id}/retry", json={}, headers={"Origin": "https://other.test"}).status_code == 403
    require_a_session(monkeypatch)
    assert retry(order_id).status_code == 401


def test_answer_returns_at_once(api, monkeypatch, finish_drafts):
    monkeypatch.setattr(source_drafter, "generate", lambda *_: {"needs_input": "Which wavelength?"})
    order_id = _start(api, "filters")["order"]["id"]
    assert finish_drafts(run_store) == [order_id]
    assert api.get(f"{PATH}/{order_id}").json()["state"] == "needs_input"
    forbid_model(monkeypatch)
    answer = {"request_id": "reply", "title": "Decision", "text": "Use 520 nm."}
    response = api.post(f"{PATH}/{order_id}/answers", json=answer)
    assert response.status_code == 202
    successor = response.json()
    assert successor["state"] == "drafting" and successor["previous_order"] == order_id
    assert successor["author"] == {"state": "queued", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    assert api.post(f"{PATH}/{order_id}/answers", json=answer).json() == successor


def test_workers_endpoint_lists_connected_workers(api, monkeypatch):
    assert api.get("/api/workers").json() == {"workers": [], "connected": False}
    run_store(lambda s: workers.seen(s, "Bench worker"), write=True)
    body = api.get("/api/workers").json()
    assert body["connected"] is True
    assert [w["worker"] for w in body["workers"]] == ["Bench worker"]
    require_a_session(monkeypatch)
    assert api.get("/api/workers").status_code == 401


def test_method_sources_endpoint_reports_the_connectors(api, monkeypatch):
    monkeypatch.setattr(sourcing, "enabled", lambda: True)
    monkeypatch.setattr(sourcing, "web_enabled", lambda: False)
    monkeypatch.setattr(sourcing, "connector_labels", lambda: ["Europe PMC"])
    assert api.get("/api/method-sources").json() == {"enabled": True, "web": False, "connectors": ["Europe PMC"]}
    require_a_session(monkeypatch)
    assert api.get("/api/method-sources").status_code == 401


def test_no_route_reaches_the_model(api, monkeypatch, finish_drafts):
    monkeypatch.setattr(source_drafter, "generate", _asks)
    order_id = _start(api)["order"]["id"]
    assert finish_drafts(run_store) == [order_id]
    forbid_model(monkeypatch)
    answered = api.post(f"{PATH}/{order_id}/answers", json={
        "request_id": "reply", "title": "Decision", "text": "Transit discoveries only."})
    assert answered.status_code == 202
    assert api.post(PATH, json=_input("filters")).status_code == 202
    project = api.post("/api/research-projects", json={"title": "Guarded"}).raise_for_status().json()
    investigated = api.post("/api/investigations", json={
        "project_id": project["id"], "objective": "Check wavelength accuracy",
        "choices": {"kind": "procedure"}, "request_id": "00000000-0000-4000-8000-000000000011"})
    assert investigated.status_code == 200
    assert api.get(PATH).status_code == 200
    assert api.get(f"{PATH}/{order_id}").status_code == 200


def test_repeated_investigation_creates_no_second_job(api, monkeypatch):
    forbid_model(monkeypatch)
    project = api.post("/api/research-projects", json={"title": "Notes archive"}).raise_for_status().json()
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        experiment, _ = store.get_experiment(project["id"])
        notes = Document("notes-1", "note", "Own notes", "me", "Some prose that is not a method.")
        store.put_experiment(replace(experiment, documents=(notes,)), allow_unassigned=True)
    body = {"project_id": project["id"], "objective": "Check wavelength accuracy",
            "choices": {"kind": "procedure"}, "request_id": "00000000-0000-4000-8000-000000000012"}
    first, second = api.post("/api/investigations", json=body), api.post("/api/investigations", json=body)
    assert first.status_code == second.status_code == 200 and first.json() == second.json()
    procedure, = [r for r in first.json()["resources"] if r["kind"] == "procedure"]
    assert procedure["status"] == "drafting"
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        assert [r[0] for r in store.connection.execute("SELECT work_order_id FROM procedure_author_jobs")] == [procedure["id"]]
        assert store.connection.execute("SELECT COUNT(*) FROM work_orders WHERE kind='procedure'").fetchone()[0] == 1
