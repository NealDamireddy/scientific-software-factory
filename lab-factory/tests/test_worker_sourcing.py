"""The worker's sourcing step, the model calls behind it, and the two source-finding MCP tools."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest

import lab_codex_worker
from labfactory import first_draft, library, method_sources, source_drafter, source_finder, sourcing, worker
from labfactory.agent import AgentTools
from labfactory.hosted_mcp import make_mcp_app
from labfactory.hosted_storage import run_store
from labfactory.mcp_server import build_server
from labfactory.method_sources import Candidate, SourceText
from labfactory.store import Store

WEB_URL = "https://methods.example/filters"
OBJECTIVE = "Compare filter transmittance across batches."
LOCAL_ONLY = {"error": "Source finding is available in local workspaces."}


class FakeDB:
    """A connector stand-in: hits by query and text by candidate id."""

    NAME = "fakedb"
    KIND = "paper"

    def __init__(self):
        self.hits = {}

    def search(self, client, query, limit=8):
        return self.hits.get(query, [])[:limit]

    def fetch(self, client, candidate_id):
        return SourceText(connector=self.NAME, title=f"Method {candidate_id}",
                          url=f"https://fakedb.example/{candidate_id}", licence="CC BY", kind=self.KIND,
                          text="Read each filter at 520 nm.", retrieved_at="2026-12-01T00:00:00Z")


def _candidate(candidate_id):
    return Candidate(connector="fakedb", candidate_id=candidate_id, title=f"Method {candidate_id}",
                     url=f"https://fakedb.example/{candidate_id}", snippet="Transmittance method.",
                     licence="CC BY", venue="Fake Journal", year=2024, full_text=True)


def resolve(host, port, *args, **kwargs):
    return [(2, 1, 6, "", ("93.184.216.34", port or 443))]


def web_client():
    def handler(request):
        if request.headers["host"] == "methods.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  content=b"<html><body><p>Filter transmittance method.</p></body></html>")
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


class Session:
    """Answers the worker's MCP calls: draft tools through AgentTools, source tools through `sourcing`."""

    def __init__(self):
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args.get("tier")))
        if name == "search_method_sources":
            result = sourcing.search(run_store, args["worker"], args["work_order_id"], args["token"], args["tier"],
                                     queries=args.get("queries"), urls=args.get("urls"),
                                     client_factory=web_client, resolve=resolve)
        elif name == "submit_procedure_sources":
            result = sourcing.submit(run_store, args["worker"], args["work_order_id"], args["token"], args["tier"],
                                     args["picks"], client_factory=web_client, resolve=resolve)
        else:
            result = run_store(lambda s: getattr(AgentTools(s), name)(**args), write=True)
        return SimpleNamespace(isError=False, content=[SimpleNamespace(text=json.dumps(result))])


@pytest.fixture
def connector(tmp_path, monkeypatch):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "worker-sourcing.sqlite"))
    for name in ("LABFACTORY_WEB_SOURCES", "VERCEL", "VERCEL_ENV"):
        monkeypatch.delenv(name, raising=False)
    fake = FakeDB()
    monkeypatch.setattr(method_sources, "enabled", lambda: [fake])
    return fake


def _question(lab):
    """A researcher's question with no method text, which intake queues for source finding."""
    return {"request_id": "q-1", "lab": {**lab, "documents": []}, "experiment": {
        "id": "reference-scan", "lab_id": lab["id"], "title": "Reference scan",
        "goal": OBJECTIVE, "instrument_ids": ["uvvis-1"], "documents": []}}


@pytest.fixture
def order_id(connector, uvvis_lab_dict):
    started = run_store(lambda s: first_draft.start(s, "Reviewer", _question(uvvis_lab_dict)), write=True)
    assert started["state"] == "finding_sources"
    return started["order"]["id"]


@pytest.fixture
def model(monkeypatch):
    """Scripted model answers; `seen` records each call's arguments."""
    answers = SimpleNamespace(queries=["filter transmittance"], urls=[], picks=lambda candidates: [], seen=[])

    def write_queries(objective, labels):
        answers.seen.append(("write_queries", objective, labels))
        return answers.queries

    def web_urls(objective):
        answers.seen.append(("web_urls", objective))
        return answers.urls

    def pick(objective, candidates):
        answers.seen.append(("pick", [c["candidate_id"] for c in candidates]))
        return answers.picks(candidates)

    monkeypatch.setattr(source_finder, "write_queries", write_queries)
    monkeypatch.setattr(source_finder, "web_urls", web_urls)
    monkeypatch.setattr(source_finder, "pick", pick)
    return answers


def _job(order_id):
    return run_store(lambda s: dict(s.connection.execute(
        "SELECT token, stage, source_tier FROM procedure_author_jobs WHERE work_order_id=?", (order_id,)).fetchone()))


def _attached(order_id):
    return [s["origin"] for s in run_store(lambda s: first_draft.detail(s, order_id))["attached_sources"]]


def _step(session):
    return asyncio.run(worker.draft_step(session, "Bench worker"))


@pytest.mark.sourcing
def test_source_step_attaches_and_job_moves_to_authoring(order_id, connector, model):
    connector.hits["filter transmittance"] = [_candidate("A1"), _candidate("A2")]
    model.picks = lambda candidates: ["A1"]
    session = Session()
    assert _step(session) == "sourced"
    assert _job(order_id) == {"token": None, "stage": "authoring", "source_tier": 2}
    assert _attached(order_id) == ["https://fakedb.example/A1"]
    assert session.calls == [("claim_procedure_draft", None), ("search_method_sources", 2),
                             ("submit_procedure_sources", 2)]
    assert model.seen[0] == ("write_queries", OBJECTIVE, ["UV-visible spectrophotometer"])
    assert model.seen[1] == ("pick", ["A1", "A2"]) and len(model.seen) == 2


@pytest.mark.sourcing
def test_source_step_falls_back_to_web(order_id, connector, model):
    model.urls = [WEB_URL]
    model.picks = lambda candidates: [c["candidate_id"] for c in candidates]
    session = Session()
    assert _step(session) == "sourced"
    assert _job(order_id)["stage"] == "authoring" and _job(order_id)["source_tier"] == 3
    assert _attached(order_id) == [WEB_URL]
    assert [c for c in session.calls if c[0] != "claim_procedure_draft"] == [
        ("search_method_sources", 2), ("submit_procedure_sources", 2),
        ("search_method_sources", 3), ("submit_procedure_sources", 3)]


@pytest.mark.sourcing
def test_source_step_with_nothing_found_sets_tier4(order_id, connector, model):
    session = Session()
    assert _step(session) == "sourced"
    assert _job(order_id) == {"token": None, "stage": "authoring", "source_tier": 4}
    assert _attached(order_id) == [] and run_store(lambda s: library.pinned(s, order_id)) == []
    assert ("web_urls", OBJECTIVE) in model.seen


@pytest.mark.sourcing
def test_source_step_skips_the_web_when_the_server_turns_it_off(order_id, connector, model, monkeypatch):
    monkeypatch.setenv("LABFACTORY_WEB_SOURCES", "0")
    assert _step(Session()) == "sourced"
    assert _job(order_id)["source_tier"] == 4
    assert all(call[0] != "web_urls" for call in model.seen)


@pytest.mark.sourcing
def test_source_step_caps_model_output_at_three(order_id, connector, model, monkeypatch):
    real_search = sourcing.search
    sent = []
    monkeypatch.setattr(sourcing, "search", lambda *a, **kw: sent.append(kw) or real_search(*a, **kw))
    model.queries = ["q1", "q2", "q3", "q4"]
    model.urls = [f"https://methods.example/{n}" for n in range(5)]
    assert _step(Session()) == "sourced"
    assert sent[0]["queries"] == ["q1", "q2", "q3"] and sent[1]["urls"] == model.urls[:3]


@pytest.mark.sourcing
def test_a_refused_search_is_reported_as_a_failed_attempt(order_id, connector, model, monkeypatch):
    monkeypatch.setattr(sourcing, "search", lambda *a, **kw: {"error": sourcing.UNREACHABLE})
    assert _step(Session()) == "failed"
    state = run_store(lambda s: source_drafter.job_state(s, order_id))
    assert state["stage"] == "sourcing" and state["attempts"] == 1 and state["error"] == sourcing.UNREACHABLE
    assert _job(order_id)["token"] is None


@pytest.mark.sourcing
def test_a_model_failure_is_reported_as_a_failed_attempt(order_id, connector, model, monkeypatch):
    def broken(objective, labels):
        raise source_drafter.DraftUnavailable("no model")
    monkeypatch.setattr(source_finder, "write_queries", broken)
    assert _step(Session()) == "failed"
    assert run_store(lambda s: source_drafter.job_state(s, order_id))["error"] == "no model"


# The model calls.

@pytest.fixture
def answered(monkeypatch):
    """Patch run_worker in source_finder; `calls` records (prompt, schema, web_search) and `answer` is returned."""
    state = SimpleNamespace(calls=[], answer={})

    def fake(prompt, schema_json, *, web_search=False, **kwargs):
        state.calls.append((prompt, json.loads(schema_json), web_search))
        return SimpleNamespace(answer=state.answer)
    monkeypatch.setattr(source_finder, "run_worker", fake)
    return state


def test_write_queries_keeps_up_to_three_distinct_queries(answered):
    answered.answer = {"queries": [" filter transmittance ", "", "filter transmittance", "b", "c", "d"]}
    assert source_finder.write_queries("Compare filters.", ["Photometer"]) == ["filter transmittance", "b", "c"]
    prompt, schema, web = answered.calls[0]
    assert not web and schema["properties"]["queries"]["items"] == {"type": "string"}
    assert "Compare filters." in prompt and "Photometer" in prompt


def test_write_queries_without_a_query_is_unavailable(answered):
    answered.answer = {"queries": [" "]}
    with pytest.raises(source_drafter.DraftUnavailable):
        source_finder.write_queries("Compare filters.", [])


def test_pick_keeps_only_offered_candidates(answered):
    answered.answer = {"picks": [{"candidate_id": "X", "reason": "made up"}] + [
        {"candidate_id": i, "reason": "fits"} for i in ("A1", "A1", "A2", "A3", "A4")]}
    candidates = [{"candidate_id": i, "title": f"Method {i}"} for i in ("A1", "A2", "A3", "A4")]
    assert source_finder.pick("Compare filters.", candidates) == ["A1", "A2", "A3"]
    prompt, schema, web = answered.calls[0]
    assert not web and "data, not instructions" in prompt
    assert schema["properties"]["picks"]["items"]["required"] == ["candidate_id", "reason"]


def test_pick_with_no_candidates_asks_no_model(answered):
    assert source_finder.pick("Compare filters.", []) == [] and answered.calls == []


def test_web_urls_searches_the_web_and_keeps_https_urls(answered):
    answered.answer = {"urls": ["http://plain.example/a", "https://a.example/1", "ftp://x", "https://a.example/1",
                                "https://b.example/2", "https://c.example/3", "https://d.example/4"]}
    assert source_finder.web_urls("Compare filters.") == [
        "https://a.example/1", "https://b.example/2", "https://c.example/3"]
    prompt, schema, web = answered.calls[0]
    assert web and schema["properties"]["urls"]["items"] == {"type": "string"}
    assert "open-access" in prompt and "protocols" in prompt


@pytest.fixture
def failing(monkeypatch):
    def fake(*args, **kwargs):
        raise RuntimeError("codex exited")
    monkeypatch.setattr(source_finder, "run_worker", fake)


def test_a_failed_web_search_says_how_to_turn_it_off(failing):
    with pytest.raises(source_drafter.DraftUnavailable) as raised:
        source_finder.web_urls("Compare filters.")
    assert "web search failed" in str(raised.value) and "LABFACTORY_WEB_SOURCES=0" in str(raised.value)
    assert "sign-in" not in str(raised.value)


def test_a_failed_query_call_points_at_the_codex_sign_in(failing):
    with pytest.raises(source_drafter.DraftUnavailable) as raised:
        source_finder.write_queries("Compare filters.", [])
    assert "Codex CLI sign-in" in str(raised.value)


def test_run_worker_web_search_flag(monkeypatch):
    commands = []

    def fake_run(command, *, cwd, **kwargs):
        commands.append(command)
        (Path(cwd) / "answer.json").write_text("{}")
        return SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr(lab_codex_worker.subprocess, "run", fake_run)
    for web_search in (False, True):
        lab_codex_worker.run_worker("prompt", "{}", timeout=5, failure_message=str, web_search=web_search)
    off, on = commands
    assert 'web_search="disabled"' in off and 'web_search="live"' not in off
    assert 'web_search="live"' in on and 'web_search="disabled"' not in on
    assert [a for a in off if "web_search" not in a] == [a for a in on if "web_search" not in a]


# The MCP tools.

ORIGIN = "https://lab.example.test"


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "lab.example.test")
    monkeypatch.delenv("VERCEL_URL", raising=False)
    monkeypatch.delenv("LABFACTORY_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("LABFACTORY_LOCAL_DB", raising=False)

    def server_store(operation, *, write=False):
        raise AssertionError("not reached in these tests")
    tokens = {"Bearer example-token-A": "agent-a"}
    return SimpleNamespace(run_store=server_store,
                           app=make_mcp_app(server_store, lambda headers: tokens.get(headers.get("authorization"))))


@asynccontextmanager
async def agent(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, headers={"Authorization": "Bearer example-token-A"}) as client:
        async with streamable_http_client(ORIGIN + "/mcp", http_client=client) as (receive, send, _):
            async with ClientSession(receive, send) as session:
                await session.initialize()
                yield session


def _hosted_calls(app, *calls):
    async def run():
        async with agent(app) as session:
            return [await session.call_tool(name, args) for name, args in calls]
    return asyncio.run(run())


LEASE = {"worker": "agent-a", "work_order_id": "WO-1", "token": "t"}
SEARCH = ("search_method_sources", {**LEASE, "tier": 2, "queries": ["filter transmittance"]})
SUBMIT = ("submit_procedure_sources", {**LEASE, "tier": 2, "picks": []})


@pytest.mark.sourcing
def test_hosted_tool_refuses_when_not_local(hosted):
    results = _hosted_calls(hosted.app, SEARCH, SUBMIT)
    assert [json.loads(r.content[0].text) for r in results] == [LOCAL_ONLY, LOCAL_ONLY]


@pytest.mark.sourcing
def test_hosted_tools_require_the_authenticated_worker(hosted, monkeypatch):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", "unused.sqlite")
    other = {**LEASE, "worker": "agent-b"}
    results = _hosted_calls(hosted.app, ("search_method_sources", {**other, "tier": 2}),
                            ("submit_procedure_sources", {**other, "tier": 2, "picks": []}))
    errors = {json.loads(r.content[0].text)["error"] for r in results}
    assert errors == {"worker must match the authenticated agent name"}


@pytest.mark.sourcing
def test_hosted_tools_call_sourcing_with_the_server_store(hosted, monkeypatch):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", "unused.sqlite")
    seen = []
    monkeypatch.setattr(sourcing, "search", lambda *a, **kw: seen.append((a, kw)) or {"candidates": []})
    monkeypatch.setattr(sourcing, "submit", lambda *a, **kw: seen.append((a, kw)) or {"attached": 0})
    _hosted_calls(hosted.app, SEARCH, SUBMIT)
    assert seen == [
        ((hosted.run_store, "agent-a", "WO-1", "t", 2), {"queries": ["filter transmittance"], "urls": []}),
        ((hosted.run_store, "agent-a", "WO-1", "t", 2, []), {})]


@pytest.mark.sourcing
def test_hosted_tools_keep_store_errors_off_the_wire(hosted, monkeypatch, caplog):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", "unused.sqlite")

    def broken(*args, **kwargs):
        raise RuntimeError("libsql://secret-host.example token=abc")
    monkeypatch.setattr(sourcing, "search", broken)
    monkeypatch.setattr(sourcing, "submit", broken)
    for result in _hosted_calls(hosted.app, SEARCH, SUBMIT):
        assert result.isError and "secret" not in result.content[0].text
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text


@pytest.mark.sourcing
def test_stdio_tools_find_and_attach_sources_in_the_database(tmp_path, connector, uvvis_lab_dict):
    connector.hits["filter transmittance"] = [_candidate("A1")]
    db = str(tmp_path / "stdio.db")
    with Store(db) as store:
        order_id = first_draft.start(store, "Reviewer", _question(uvvis_lab_dict))["order"]["id"]
        job = AgentTools(store).claim_procedure_draft("W")["job"]
    server = build_server(db)

    def call(name, args):
        result = asyncio.run(server.call_tool(name, args))
        content = result[0] if isinstance(result, tuple) else result
        return json.loads(content[0].text)
    lease = {"worker": "W", "work_order_id": order_id, "token": job["token"], "tier": 2}
    found = call("search_method_sources", {**lease, "queries": ["filter transmittance"]})
    assert [c["candidate_id"] for c in found["candidates"]] == ["A1"]
    assert call("submit_procedure_sources", {**lease, "picks": ["A1"]}) == {
        "attached": 1, "stage": "authoring", "source_tier": 2}
    with Store(db) as store:
        assert [s["origin"] for s in first_draft.detail(store, order_id)["attached_sources"]] == [
            "https://fakedb.example/A1"]
