import json
import os
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from labfactory import memory, memory_reuse
from labfactory.hosted import application
from labfactory.hosted_auth import password_hash, token_digest
from labfactory.store import Store
from labfactory.workorders import WorkOrders

ORIGIN = "https://localhost"
PASSWORD = "disposable test reviewer password"
LAB = "emory-biophys"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "portal.sqlite"))
    monkeypatch.setenv("LABFACTORY_SESSION_KEY", "test-session-secret-with-at-least-32-characters")
    monkeypatch.setenv("LABFACTORY_REVIEWERS", json.dumps({"Ada": password_hash(PASSWORD)}))
    monkeypatch.setenv("LABFACTORY_AGENTS", json.dumps({"spectrometer-agent": token_digest("disposable test worker token")}))
    with TestClient(application, base_url=ORIGIN, headers={"Origin": ORIGIN}) as session:
        yield session


@pytest.fixture
def lab(client, uvvis_lab_dict):
    assert client.post("/api/login", json={"name": "Ada", "password": PASSWORD}).status_code == 200
    client.post("/api/context/lab", json=uvvis_lab_dict).raise_for_status()
    return client


def test_memory_api_note_promote_flow(lab):
    assert lab.post(f"/api/memory/labs/{LAB}/stewards", json={"person": "Ada"}).status_code == 201
    note = lab.post(f"/api/memory/labs/{LAB}/notes", json={"text": "Warm the lamp for ten minutes."})
    assert note.status_code == 201 and note.json()["verified"] is False
    queue = lab.get(f"/api/memory/labs/{LAB}/queue").raise_for_status().json()
    assert [n["id"] for n in queue["observed"]] == [note.json()["id"]]
    assert lab.get(f"/api/memory/labs/{LAB}").status_code == 200
    promoted = lab.post(f"/api/memory/nodes/{note.json()['id']}/promote", json={})
    assert promoted.status_code == 200
    detail = lab.get(f"/api/memory/nodes/{note.json()['id']}?depth=2").raise_for_status().json()
    assert detail["node"]["verified"] is True
    assert lab.post(f"/api/memory/nodes/{note.json()['id']}/retire", json={"reason": "Outdated"}).status_code == 200
    assert lab.post(f"/api/memory/nodes/{note.json()['id']}/dismiss", json={}).status_code == 400
    assert lab.post(f"/api/memory/labs/{LAB}/notes", json={"text": "x", "extra": 1}).status_code == 400


def test_memory_api_non_steward_gets_403(lab):
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        memory.add_steward(store, LAB, "pi", "pi")
    note = lab.post(f"/api/memory/labs/{LAB}/notes", json={"text": "Cuvette scratched."}).raise_for_status().json()
    assert lab.post(f"/api/memory/nodes/{note['id']}/promote", json={}).status_code == 403
    assert lab.post(f"/api/memory/labs/{LAB}/stewards", json={"person": "Ada"}).status_code == 403


def test_memory_api_rejects_unknown_entry_404(lab):
    assert lab.post(f"/api/memory/labs/{LAB}/gossip", json={"text": "x"}).status_code == 404
    assert lab.post("/api/memory/nodes/mem-0/archive", json={}).status_code == 404
    assert lab.get("/api/memory/labs/no-such-lab").status_code == 404
    client = TestClient(application, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert client.get(f"/api/memory/labs/{LAB}").status_code == 401


def test_memory_api_reuse_decision(client):
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        demo = memory_reuse.seed_demo(store)
        memory.add_steward(store, demo["lab_id"], "Ada", "Demo PI")
    assert client.post("/api/login", json={"name": "Ada", "password": PASSWORD}).status_code == 200
    body = {"resource_id": demo["procedure"], "project_id": demo["projects"][1], "decision": "allow",
            "note": "Lamp replaced; output checked."}
    res = client.post("/api/memory/reuse", json=body)
    assert res.status_code == 201
    assert res.json()["decision"] == "allow" and res.json()["actor"] == "Ada"
    assert [w["code"] for w in res.json()["warnings"]]
    assert client.post("/api/memory/reuse", json={**body, "decision": "maybe"}).status_code == 400
    assert client.post("/api/memory/reuse", json={"resource_id": "x"}).status_code == 400


def _raw(client, path, text):
    return client.post(path, content=text, headers={"Content-Type": "application/json"})


def test_memory_api_rejects_non_finite_numbers(lab):
    assert lab.post(f"/api/memory/labs/{LAB}/stewards", json={"person": "Ada"}).status_code == 201
    calibration = ('{"instrument_id": "uvvis-1", "calibration": {"performed_at": "2026-11-01", '
                   '"performed_by": "Ada", "curve": {"s": %s}}}')
    for value in ("NaN", "Infinity", "-Infinity"):
        assert _raw(lab, f"/api/memory/labs/{LAB}/calibrations", calibration % value).status_code == 400
    for path, body in ((f"/api/memory/labs/{LAB}/notes", '{"text": "x", "note_type": NaN}'),
                       ("/api/memory/reuse", '{"resource_id": "x", "project_id": "y", "decision": Infinity, "note": "ok"}'),
                       ("/api/memory/nodes/mem-0/promote", '{"note": -Infinity}')):
        response = _raw(lab, path, body)
        assert response.status_code == 400 and "finite" in response.json()["error"]
    assert lab.get(f"/api/memory/labs/{LAB}/queue").status_code == 200
    assert lab.post(f"/api/memory/labs/{LAB}/calibrations", json={"instrument_id": "uvvis-1", "calibration": {
        "performed_at": "2026-11-01", "performed_by": "Ada", "curve": {"s": 1.0}}}).status_code == 201
    assert lab.get(f"/api/memory/labs/{LAB}/queue").status_code == 200


def test_memory_api_rejects_malformed_fields(lab):
    note = lab.post(f"/api/memory/labs/{LAB}/notes", json={"text": "first"}).json()
    for about in ([{"id": note["id"]}], note["id"], [5]):
        assert lab.post(f"/api/memory/labs/{LAB}/notes", json={"text": "x", "about": about}).status_code == 400
    assert lab.post(f"/api/memory/labs/{LAB}/stewards", json={"person": "Ada"}).status_code == 201
    for value in ({}, 5):
        assert lab.post(f"/api/memory/nodes/{note['id']}/promote", json={"note": value}).status_code == 400
    for depth in ("²", "1" * 400, "0x2", "-1", "", "1234"):
        assert lab.get(f"/api/memory/nodes/{note['id']}", params={"depth": depth}).status_code == 400
    assert lab.get(f"/api/memory/nodes/{note['id']}", params={"depth": "3"}).status_code == 200
    assert lab.post(f"/api/memory/labs/{LAB}/stewards", json={"person": "\x07"}).status_code == 400


def test_investigation_waiting_on_steward_is_a_question(client):
    with Store(os.environ["LABFACTORY_LOCAL_DB"]) as store:
        demo = memory_reuse.seed_demo(store)
        title = WorkOrders(store).get(demo["procedure"]).objective
    assert client.post("/api/login", json={"name": "Ada", "password": PASSWORD}).status_code == 200
    body = {"project_id": demo["projects"][1], "objective": title, "request_id": str(uuid4()), "choices": {}}
    res = client.post("/api/investigations", json=body)
    assert res.status_code == 200
    result = res.json()
    assert result["field"] == "procedure" and result["question"].startswith("A lab steward must decide whether")
    assert [o["id"] for o in result["options"]] == [demo["procedure"], "new"]
    assert [w["code"] for w in result["needs_decision"][0]["warnings"]] == ["maintenance"]
    queue = client.get(f"/api/memory/labs/{demo['lab_id']}/queue").json()
    assert [r["resource_title"] for r in queue["reuse"]] == [title]
