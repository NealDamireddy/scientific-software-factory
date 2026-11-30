from copy import deepcopy
import json
import os
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from labfactory.artifacts import ARTIFACT_EXAMPLES
from labfactory.context import canonical_digest
from labfactory.hosted import application
from labfactory.hosted_auth import SESSION_COOKIE, password_hash, token_digest
from labfactory.store import Store
from labfactory.workorders import WorkOrders


def test_b12_browser_example_checks_approval_and_stores_result(client):
    assert client.get("/api/b12").status_code == 401
    assert client.post("/api/b12/orders", json={}).status_code == 401
    login(client)
    assert client.get("/api/b12").json()["orders"] == []
    order = client.post("/api/b12/orders", json={})
    assert order.status_code == 201
    id = order.json()["id"]
    path = f"/api/b12/orders/{id}/readings"
    detail = client.get(f"/api/orders/{id}?submission=latest").json()
    sub, = detail["submissions"]
    assert sub["worker"] == "Codex (bundled example)"
    assert sub["artifact_digest"] == canonical_digest(sub["artifact"])
    assert sub["rendered"] == sub["artifact"]["source"]
    assert sub["rendered"] == (Path(__file__).parents[1] / "src/labfactory/b12_example.py").read_text()
    assert any(check["name"] == "Alternate slope" and check["passed"] for check in sub["results"])
    assert all(check["passed"] for check in sub["results"])
    assert client.post(path, json={"readings": [0.1]}).status_code == 400
    assert client.post(path, json={"readings": [0.102, 0.1024, 0.1028]},
                       headers={"Origin": "https://external.test"}).status_code == 403
    dataset = client.post(path, json={"readings": [0.102, 0.1024, 0.1028]}).json()
    assert dataset["result"] is None
    run = f"{path}/{dataset['id']}/run"
    assert client.post(run, json={"submission": 1}).status_code == 409
    assert client.post(f"/api/orders/{id}/approve", json={"submission": 1, "expected_reviewer": "Ada"}).status_code == 200
    assert client.post(run, json={"submission": 2}).status_code == 409
    receipt = client.post(run, json={"submission": 1}).json()
    assert receipt["status"] == "estimated" and receipt["concentration_mg_l"] == pytest.approx(16)
    assert receipt["approved_by"] == "Ada" and receipt["artifact_digest"] == sub["artifact_digest"]
    assert client.post(run, json={"submission": 1}).json() == receipt
    outlier = client.post(path, json={"readings": [0.09, 0.10, 0.16]}).json()
    withheld = client.post(f"{path}/{outlier['id']}/run", json={"submission": 1}).json()
    assert withheld["status"] == "withheld" and withheld["concentration_mg_l"] is None
    assert "Replicate 3" in withheld["reason"]
    assert len(client.get(path).json()["readings"]) == 2
    assert client.get("/api/b12").json()["orders"][0]["status"] == "released"


def test_new_agent_analysis_remains_open_for_external_worker(client):
    login(client)
    assert client.post("/api/example", json={}).status_code == 201
    unsupported = client.post("/api/orders", json={
        "experiment_id": "b12-vial-a", "kind": "analysis_app", "objective": "Analyze uncalibrated readings",
    })
    assert unsupported.status_code == 409 and "calibration" in unsupported.json()["error"]
    res = client.post("/api/b12/orders", json={"mode": "agent"})
    assert res.status_code == 201
    detail = client.get("/api/orders/" + res.json()["id"]).json()
    assert detail["order"]["status"] == "open" and not detail["submissions"]


ORIGIN = "https://localhost"
PASSWORD = "disposable test reviewer password"
AGENT_TOKEN = "disposable test worker token"


@pytest.fixture(scope="module")
def reviewer_record():
    return json.dumps({"Ada": password_hash(PASSWORD)})


@pytest.fixture
def client(tmp_path, monkeypatch, reviewer_record):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "portal.sqlite"))
    monkeypatch.setenv("LABFACTORY_SESSION_KEY", "test-session-secret-with-at-least-32-characters")
    monkeypatch.setenv("LABFACTORY_REVIEWERS", reviewer_record)
    monkeypatch.setenv("LABFACTORY_AGENTS", json.dumps({"spectrometer-agent": token_digest(AGENT_TOKEN)}))
    with TestClient(application, base_url=ORIGIN, headers={"Origin": ORIGIN}) as session:
        yield session


def login(client):
    res = client.post("/api/login", json={"name": "Ada", "password": PASSWORD})
    assert res.status_code == 200
    assert res.json() == {"reviewer": "Ada", "agent_names": ["spectrometer-agent"]}
    return res


def submit_candidate(order_id, kind, worker, wavelength):
    artifact = deepcopy(ARTIFACT_EXAMPLES[kind])
    step = artifact["steps"][-1]
    action = step if kind == "run_plan" else step["action"]
    action["settings"][0]["value"] = wavelength
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        orders = WorkOrders(store)
        orders.claim(order_id, worker)
        assert orders.submit(order_id, worker, artifact).passed
    return artifact


def test_named_login_role_isolation_and_signout(client):
    assert client.get("/api/session").json() == {"reviewer": None}
    for name, password in [("Ada", "wrong"), ("nobody", PASSWORD)]:
        res = client.post("/api/login", json={"name": name, "password": password})
        assert res.status_code == 401
        assert SESSION_COOKIE not in res.cookies

    # A worker can authenticate to MCP without gaining reviewer access.
    client.headers["Authorization"] = "Bearer " + AGENT_TOKEN
    for path in ["/api/orders", "/api/orders/WO-1"]:
        assert client.get(path).status_code == 401
    for path in ["/api/example", "/api/orders", "/api/context/lab", "/api/context/experiment",
                 "/api/orders/WO-1/approve", "/api/orders/WO-1/reject"]:
        assert client.post(path, json={}).status_code == 401
    del client.headers["Authorization"]
    res = login(client)
    cookie = res.headers["set-cookie"].lower()
    assert SESSION_COOKIE.lower() in cookie
    for attribute in ("httponly", "secure", "samesite=strict", "path=/"):
        assert attribute in cookie
    data = client.get("/api/orders")
    assert data.json() == {"orders": []}
    assert "no-store" in data.headers["cache-control"]
    assert client.get("/api/orders/missing").status_code == 404
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    assert client.post("/api/logout", json={}).json() == {"reviewer": None}
    assert SESSION_COOKIE not in client.cookies
    assert client.get("/api/orders").status_code == 401


def test_reviewer_password_rotation_revokes_existing_session(client, monkeypatch):
    login(client)
    monkeypatch.setenv("LABFACTORY_REVIEWERS", json.dumps({"Ada": password_hash("replacement password")}))
    assert client.get("/api/session").json() == {"reviewer": None}
    assert client.get("/api/orders").status_code == 401


def test_public_review_without_reviewer_credentials_or_cookies(client, monkeypatch):
    monkeypatch.setenv("LABFACTORY_PUBLIC_REVIEW", "1")
    monkeypatch.delenv("LABFACTORY_REVIEWERS")
    monkeypatch.delenv("LABFACTORY_SESSION_KEY")
    session = client.get("/api/session")
    assert session.status_code == 200
    assert session.json()["reviewer"] == "Public reviewer"
    assert session.json()["access_mode"] == "public"
    assert SESSION_COOKIE not in session.cookies
    assert client.get("/api/orders").json() == {"orders": []}
    login_response = client.post("/api/login", json={"name": "Ada", "password": "unused"})
    assert login_response.status_code == 200
    assert login_response.json()["reviewer"] == "Public reviewer"
    assert SESSION_COOKIE not in login_response.cookies
    assert client.post("/api/logout", json={}).status_code == 409
    assert client.get("/api/session").json()["reviewer"] == "Public reviewer"
    assert client.post("/api/example", json={}, headers={"Origin": "https://another.example"}).status_code == 403
    del client.headers["Origin"]
    assert client.post("/api/example", json={}).status_code == 403
    assert client.get("/api/orders").json() == {"orders": []}


def test_public_review_preserves_named_history_and_attributes_numbered_approval(client, monkeypatch):
    login(client)
    old_order = client.post("/api/example", json={}).json()["id"]
    old_path = "/api/orders/" + old_order
    submit_candidate(old_order, "run_plan", "spectrometer-agent", 550)
    assert client.post(old_path + "/approve", json={"submission": 1}).status_code == 200
    old_history = client.get(old_path).json()["history"]
    assert old_history[-1]["actor"] == "Ada"

    monkeypatch.setenv("LABFACTORY_PUBLIC_REVIEW", "1")
    assert SESSION_COOKIE in client.cookies
    assert client.get("/api/session").json()["reviewer"] == "Public reviewer"
    assert client.get(old_path).json()["history"] == old_history
    client.cookies.clear()
    order = client.post("/api/example", json={}).json()["id"]
    path = "/api/orders/" + order
    submit_candidate(order, "run_plan", "spectrometer-agent", 550)
    assert client.post(path + "/reject", json={"submission": 1, "reason": "Revise the setting."}).status_code == 200
    second = submit_candidate(order, "run_plan", "spectrometer-agent", 550.0004)
    review = client.get(path, params={"submission": "latest"}).json()["submissions"][0]
    assert (review["number"], review["artifact_digest"]) == (2, canonical_digest(second))
    assert client.post(path + "/approve", json={"submission": 1}).status_code == 409
    assert client.post(path + "/approve", json={"submission": 2, "expected_reviewer": "Ada"}).status_code == 409
    assert client.post(path + "/approve", json={"submission": 2, "expected_reviewer": "Public reviewer"}).status_code == 200
    released = client.get(path).json()
    assert released["order"]["released_submission"] == 2
    approved = released["history"][-1]
    assert (approved["event"], approved["actor"], approved["submission"], approved["note"]) == (
        "approved", "Public reviewer", 2, review["artifact_digest"],
    )
    monkeypatch.delenv("LABFACTORY_PUBLIC_REVIEW")
    assert client.get(path).status_code == 401


def test_public_review_keeps_mcp_worker_only(client, monkeypatch):
    login(client)
    monkeypatch.setenv("LABFACTORY_PUBLIC_REVIEW", "1")
    monkeypatch.delenv("LABFACTORY_REVIEWERS")
    monkeypatch.delenv("LABFACTORY_SESSION_KEY")
    del client.headers["Origin"]
    client.headers["Accept"] = "application/json, text/event-stream"
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert client.post("/mcp", json=rpc).status_code == 401
    assert client.post("/mcp", json=rpc, headers={"Authorization": "Bearer invalid"}).status_code == 401
    allowed = client.post("/mcp", json=rpc, headers={"Authorization": "Bearer " + AGENT_TOKEN})
    assert allowed.status_code == 200
    assert {tool["name"] for tool in allowed.json()["result"]["tools"]} == {
        "list_work_orders", "get_work_order_context", "claim_work_order", "submit_artifact",
    }


def test_writes_require_same_origin_json_object(client):
    login(client)
    assert client.post("/api/example", headers={"Origin": "https://another.example"}, json={}).status_code == 403
    del client.headers["Origin"]
    assert client.post("/api/example", json={}).status_code == 403
    client.headers["Origin"] = ORIGIN
    assert client.post("/api/example", content="{}", headers={"Content-Type": "text/plain"}).status_code == 415
    for body in ["[]", "{", '{"id":"a","id":"b"}']:
        res = client.post("/api/context/lab", content=body, headers={"Content-Type": "application/json"})
        assert res.status_code == 400
        assert res.json()["error"]
    assert client.get("/api/orders").json() == {"orders": []}


def test_context_imports_pin_the_order_and_render_procedure(client, uvvis_lab_dict, b12_experiment_dict):
    login(client)
    for kind, record in [("lab", uvvis_lab_dict), ("experiment", b12_experiment_dict)]:
        res = client.post("/api/context/" + kind, json=record)
        assert res.status_code == 200
        assert res.json()["id"] == record["id"]
        assert res.json()["revision"] == 1
    created = client.post("/api/orders", json={
        "experiment_id": b12_experiment_dict["id"], "kind": "procedure", "objective": "Review cuvette handling",
    })
    assert created.status_code == 201
    order_id = created.json()["id"]
    b12_experiment_dict["title"] = "Revised reference solution"
    uvvis_lab_dict["name"] = "Revised teaching lab"
    assert client.post("/api/context/lab", json=uvvis_lab_dict).json()["revision"] == 2
    assert client.post("/api/context/experiment", json=b12_experiment_dict).json()["revision"] == 2
    artifact = submit_candidate(order_id, "procedure", "worker-a", 550.0004)
    detail = client.get("/api/orders/" + order_id).json()
    assert [(e["event"], e["actor"]) for e in detail["history"] if e["event"] == "created"] == [("created", "Ada")]
    assert detail["order"]["experiment_revision"] == detail["order"]["lab_revision"] == 1
    sub, = detail["submissions"]
    assert sub["artifact_digest"] == canonical_digest(artifact)
    for expected in ("sop-cuvette", "b12-protocol", "1 mL", "uvvis-1", "read_absorbance", "550.0004 nm"):
        assert expected in sub["rendered"]
    # The example endpoint reuses the latest imported records.
    example = client.post("/api/example", json={})
    assert example.status_code == 201
    example_detail = client.get("/api/orders/" + example.json()["id"]).json()
    assert [(e["event"], e["actor"]) for e in example_detail["history"]] == [("created", "Ada")]
    second = example_detail["order"]
    assert second["lab_revision"] == second["experiment_revision"] == 2


def test_numbered_review_preserves_submissions_and_records_exact_digest(client):
    login(client)
    res = client.post("/api/example", json={})
    assert res.status_code == 201
    order_id = res.json()["id"]
    path = "/api/orders/" + order_id
    first = submit_candidate(order_id, "run_plan", "worker-a", 550)
    for number in [False, 0, 1.0, "1", None]:
        assert client.post(path + "/approve", json={"submission": number}).status_code == 400
    assert client.post(path + "/reject", json={"submission": 1, "reason": " "}).status_code == 409
    res = client.post(path + "/reject", json={"submission": 1, "reason": "Use the revised setpoint."})
    assert res.json() == {"id": order_id, "status": "open"}
    second = submit_candidate(order_id, "run_plan", "worker-b", 550.0004)
    stale = client.post(path + "/approve", json={"submission": 1})
    assert stale.status_code == 409 and "latest" in stale.json()["error"]
    review = client.get(path).json()
    assert review["order"]["status"] == "in_review"
    assert [s["artifact_digest"] for s in review["submissions"]] == [canonical_digest(first), canonical_digest(second)]
    first_sub, second_sub = review["submissions"]
    assert (first_sub["number"], first_sub["worker"], first_sub["artifact"]) == (1, "worker-a", first)
    assert (second_sub["number"], second_sub["worker"], second_sub["artifact"]) == (2, "worker-b", second)
    assert all(check["passed"] and check["detail"] for check in second_sub["results"])
    assert "550.0004 nm" in second_sub["rendered"]
    assert client.post(path + "/approve", json={"submission": 2}).json() == {"id": order_id, "status": "released"}
    final = client.get(path).json()
    assert final["order"]["released_submission"] == 2
    decisions = [(e["event"], e["actor"], e["submission"], e["note"]) for e in final["history"]
                 if e["event"] in ("approved", "rejected")]
    assert decisions == [("rejected", "Ada", 1, "Use the revised setpoint."), ("approved", "Ada", 2, canonical_digest(second))]


def test_review_modal_binds_the_visible_reviewer_after_another_tab_signs_in(client, monkeypatch):
    monkeypatch.setenv("LABFACTORY_REVIEWERS", json.dumps({
        "Ada": password_hash(PASSWORD), "Grace": password_hash("second reviewer password"),
    }))
    login(client)
    order_id = client.post("/api/example", json={}).json()["id"]
    submit_candidate(order_id, "run_plan", "spectrometer-agent", 550)
    path = "/api/orders/" + order_id
    assert client.post("/api/login", json={"name": "Grace", "password": "second reviewer password"}).status_code == 200
    for action, fields in [("approve", {}), ("reject", {"reason": "Recheck."})]:
        stale = client.post(path + "/" + action, json={"submission": 1, "expected_reviewer": "Ada", **fields})
        assert stale.status_code == 409 and "Reviewer changed" in stale.json()["error"]
    assert client.get(path).json()["order"]["status"] == "in_review"
    assert client.post(path + "/approve", json={"submission": 1, "expected_reviewer": "Grace"}).status_code == 200
    assert client.get(path).json()["history"][-1]["actor"] == "Grace"


def test_large_order_uses_indexed_submission_and_history_pages(client):
    login(client)
    order_id = client.post("/api/example", json={}).json()["id"]
    path = "/api/orders/" + order_id
    artifact = deepcopy(ARTIFACT_EXAMPLES["run_plan"])
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        orders = WorkOrders(store)
        for n in range(1, 25):
            orders.claim(order_id, "worker")
            artifact["steps"][0]["settings"][0]["value"] = 500 + n
            assert orders.submit(order_id, "worker", artifact).passed
            orders.reject(order_id, "Ada", n, "Review notes " * 18000)
    complete = client.get(path)
    assert len(complete.content) > 4_500_000
    assert complete.headers["content-type"] == "application/json"
    assert "content-length" not in complete.headers
    full = complete.json()
    page = client.get(path, params={"submission": "latest"}).json()
    assert [s["number"] for s in page["submissions"]] == [24]
    assert page["older_submission"] == 23
    old = client.get(path, params={"submission": page["older_submission"]}).json()
    assert old["submissions"] == full["submissions"][22:23] and old["history"] == []
    assert client.get(path, params={"submission": 1}).json()["older_submission"] is None
    assert client.get(path, params={"submission": 25}).status_code == 404
    assert client.get(path, params={"before_event": "invalid"}).status_code == 400
    history = page["history"]
    while page["before_event"]:
        page = client.get(path, params={"before_event": page["before_event"]}).json()
        assert page["submissions"] == []
        history = page["history"] + history
    assert history == full["history"]


def test_procedure_demo_and_saved_experiment_intake(client):
    assert client.get("/api/procedures").status_code == 401
    login(client)
    demo = client.post("/api/procedures", json={"demo": True}).json()["id"]
    get = lambda id: client.get("/api/orders/" + id + "?submission=latest").json()
    first = get(demo)
    assert first["draft"]["demo"] and "Which wavelength" in first["submissions"][0]["rendered"]
    assert client.post("/api/orders/" + demo + "/approve", json={"submission": 1, "expected_reviewer": "Ada"}).status_code == 409
    followup = client.post("/api/procedures/" + demo + "/source", json={}).json()["id"]
    assert get(demo)["draft"]["next_order"] == followup
    detail = get(followup)
    assert detail["draft"]["previous_order"] == demo and detail["order"]["status"] == "in_review"
    assert "passage 1: For the simulated" in detail["submissions"][0]["rendered"]
    assert client.get("/api/procedures").json()["experiments"] == []
    assert client.post("/api/example", json={}).status_code == 201
    created = client.post("/api/procedures", json={"experiment_id": "b12-vial-a"})
    assert created.status_code == 201
    detail = get(created.json()["id"])
    assert detail["order"]["status"] == "open" and not detail["draft"]["demo"]


def test_first_draft_http_without_an_external_agent(client):
    path = "/api/procedure-drafts"
    body = {"request_id": "first", "lab": {"id": "archive", "name": "Archive", "documents": [], "instruments": []},
            "experiment": {"id": "log-review", "lab_id": "archive", "title": "Reading log", "goal": "Compare reading logs.",
                           "documents": [], "instrument_ids": []}}
    assert client.post(path, json=body).status_code == 401
    login(client)
    assert client.post(path, headers={"Origin": "https://other.test"}, json=body).status_code == 403
    res = client.post(path, json=body)
    assert res.status_code == 201 and res.json()["state"] == "needs_input"
    parent = path + "/" + res.json()["order"]["id"]
    assert client.get(parent).json()["question"] == res.json()["question"]
    reply = client.post(parent + "/answers", json={"request_id": "answer", "title": "Log method",
                                                  "text": "Compare the reading logs.\nRecord the matching IDs."})
    assert reply.status_code == 201 and reply.json()["state"] == "in_review"
    assert len(reply.json()["submission"]["artifact"]["steps"]) == 2
    assert client.get(parent).json()["next_order"] == reply.json()["order"]["id"]
    assert client.post(path, json={"request_id": "bad", "experiment_id": []}).status_code == 400
