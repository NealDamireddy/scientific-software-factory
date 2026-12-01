import asyncio
from contextlib import asynccontextmanager
import json
import sys
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
import pytest

from labfactory import first_draft, source_drafter, workers
from labfactory.agent import AgentTools
from labfactory.context import experiment_from_dict, lab_from_dict
from labfactory.hosted_mcp import make_mcp_app
from labfactory.procedure_drafts import passages
from labfactory.store import Store
from labfactory.workorders import WorkOrders

FIXTURE = Path(__file__).parent / "fixtures" / "procedure_drafts" / "filters.json"
ORIGIN = "https://lab.example.test"
NAMES = {"claim_procedure_draft", "submit_procedure_draft", "fail_procedure_draft", "worker_check_in"}


@pytest.fixture(autouse=True)
def model(monkeypatch):
    def prepare(lab, exp, context, timeout):
        refs = [{"document": p["document"], "passage": p["passage"], "quote": p["text"]}
                for p in passages(lab, exp)]
        return [{"index": 1, "search": "study design", "finding": "Use the supplied study design.",
                 "status": "resolved", "question": "", "goal_quote": "", "hits": [], "evidence": refs}]

    def generate(context, feedback):
        selected = context["passages"]
        return {"steps": [{
            "text": "Measure each identified filter.",
            "citations": list(dict.fromkeys(p["document"] for p in selected)),
            "evidence": [{"document": p["document"], "passage": p["passage"], "quote": p["text"]}
                         for p in selected],
            "action": {"instrument_id": "photometer-1", "command": "read_transmittance",
                       "settings": [{"parameter": "wavelength", "value": 520, "unit": "nm"}]}}]}

    monkeypatch.setattr(source_drafter.decision_evidence, "prepare", prepare)
    monkeypatch.setattr(source_drafter.decision_evidence, "review", lambda *_: [
        {"index": 1, "steps": [1], "passed": True, "reason": "Implements the study decision."}])
    monkeypatch.setattr(source_drafter, "generate", generate)


def _start(store):
    data = {**json.loads(FIXTURE.read_text()), "request_id": "filter-comparison"}
    return first_draft.start(store, "Reviewer", data)["order"]["id"]


def _rebuilt(job):
    return (lab_from_dict(job["lab"]), experiment_from_dict(job["experiment"], allow_unassigned=True),
            job["context"])


def _submission(store, order_id):
    return WorkOrders(store).submission(order_id)


def test_claim_records_presence_and_returns_a_job(store):
    assert AgentTools(store).claim_procedure_draft("Bench worker") == {"job": None}
    assert workers.active(store)[0]["worker"] == "Bench worker"
    order_id = _start(store)
    job = AgentTools(store).claim_procedure_draft("Bench worker")["job"]
    assert job["work_order_id"] == order_id and job["token"]


def test_check_in_records_presence_and_claims_nothing(store):
    order_id = _start(store)
    assert AgentTools(store).worker_check_in("Bench worker") == {"worker": "Bench worker"}
    assert workers.active(store)[0]["worker"] == "Bench worker"
    assert source_drafter.job_state(store, order_id)["state"] == "queued"
    assert "error" in AgentTools(store).worker_check_in("")


def test_claim_with_an_invalid_worker_name_is_an_error_result(store):
    assert "error" in AgentTools(store).claim_procedure_draft("")


def test_submit_commits_an_authored_draft(store):
    order_id = _start(store)
    tools = AgentTools(store)
    job = tools.claim_procedure_draft("Bench worker")["job"]
    outcome = source_drafter.author(*_rebuilt(job))
    result = tools.submit_procedure_draft("Bench worker", order_id, job["token"], outcome)
    assert result["work_order_id"] == order_id and result["state"]
    assert _submission(store, order_id) is not None


def test_submit_rejects_a_candidate_that_fails_verification(store):
    order_id = _start(store)
    tools = AgentTools(store)
    job = tools.claim_procedure_draft("Bench worker")["job"]
    outcome = {**source_drafter.author(*_rebuilt(job)), "candidate": {"steps": []}}
    result = tools.submit_procedure_draft("Bench worker", order_id, job["token"], outcome)
    assert "failed verification" in result["error"]
    assert _submission(store, order_id) is None
    state = tools.fail_procedure_draft("Bench worker", order_id, job["token"], "verification failed")
    assert state["state"] == "queued" and state["attempts"] == 1


def test_submit_with_a_stale_token_is_refused(store):
    order_id = _start(store)
    tools = AgentTools(store)
    job = tools.claim_procedure_draft("Bench worker")["job"]
    outcome = source_drafter.author(*_rebuilt(job))
    result = tools.submit_procedure_draft("Bench worker", order_id, "stale", outcome)
    assert "no longer held" in result["error"]
    assert _submission(store, order_id) is None


@pytest.mark.usefixtures("no_spacing")
def test_fail_counts_the_attempt(store):
    order_id = _start(store)
    tools = AgentTools(store)
    job = tools.claim_procedure_draft("Bench worker")["job"]
    assert tools.fail_procedure_draft("Bench worker", order_id, job["token"], "boom") == \
        {"state": "queued", "stage": "authoring", "attempts": 1, "error": "boom", "retry_in": 0}


def test_fail_after_the_draft_was_recorded_still_returns_an_object(store):
    order_id = _start(store)
    tools = AgentTools(store)
    job = tools.claim_procedure_draft("Bench worker")["job"]
    tools.submit_procedure_draft("Bench worker", order_id, job["token"], source_drafter.author(*_rebuilt(job)))
    assert tools.fail_procedure_draft("Bench worker", order_id, job["token"], "late") == \
        {"state": None, "attempts": 0, "error": None}


@asynccontextmanager
async def hosted_session(app, token):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, headers={"Authorization": "Bearer " + token}) as client:
        async with streamable_http_client(ORIGIN + "/mcp", http_client=client) as (receive, send, _):
            async with ClientSession(receive, send) as session:
                await session.initialize()
                yield session


async def call(session, name, arguments):
    result = await session.call_tool(name, arguments)
    assert not result.isError, result.content
    return json.loads(result.content[0].text)


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    path = tmp_path / "lab.db"
    with Store(path) as store:
        order_id = _start(store)

    def run_store(operation, *, write=False):
        with Store(path) as store:
            return operation(store)

    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "lab.example.test")
    monkeypatch.delenv("VERCEL_URL", raising=False)
    monkeypatch.delenv("LABFACTORY_PUBLIC_ORIGIN", raising=False)
    tokens = {"Bearer token-a": "agent-a", "Bearer token-b": "agent-b"}
    return make_mcp_app(run_store, lambda headers: tokens.get(headers.get("authorization"))), path, order_id


def test_hosted_tools_require_the_callers_own_name(hosted):
    app, path, order_id = hosted

    async def run():
        async with hosted_session(app, "token-a") as session:
            job = (await call(session, "claim_procedure_draft", {"worker": "agent-a"}))["job"]
            assert job["work_order_id"] == order_id
            outcome = source_drafter.author(*_rebuilt(job))
            args = {"work_order_id": order_id, "token": job["token"]}
            for name, extra in (("claim_procedure_draft", {}),
                                ("submit_procedure_draft", {"outcome": outcome}),
                                ("fail_procedure_draft", {"error": "boom"})):
                assert "error" in await call(session, name, {"worker": "agent-b", **(args if extra else {}), **extra})
            huge = {**outcome, "padding": "x" * (512 * 1024)}
            assert "error" in await call(session, "submit_procedure_draft", {"worker": "agent-a", **args, "outcome": huge})
            with Store(path) as store:
                assert _submission(store, order_id) is None
                assert source_drafter.job_state(store, order_id) == {"state": "running", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
            done = await call(session, "submit_procedure_draft", {"worker": "agent-a", **args, "outcome": outcome})
            assert done["work_order_id"] == order_id
            assert await call(session, "claim_procedure_draft", {"worker": "agent-a"}) == {"job": None}
            assert await call(session, "worker_check_in", {"worker": "agent-a"}) == {"worker": "agent-a"}
            assert "error" in await call(session, "worker_check_in", {"worker": "agent-b"})

    asyncio.run(run())


def test_fail_after_the_draft_was_recorded_returns_an_object_on_both_transports(hosted, tmp_path):
    app, _, order_id = hosted
    stale = {"state": None, "attempts": 0, "error": None}

    async def run(session, worker):
        job = (await call(session, "claim_procedure_draft", {"worker": worker}))["job"]
        args = {"worker": worker, "work_order_id": job["work_order_id"], "token": job["token"]}
        outcome = source_drafter.author(*_rebuilt(job))
        assert (await call(session, "submit_procedure_draft", {**args, "outcome": outcome}))["state"]
        assert await call(session, "fail_procedure_draft", {**args, "error": "late"}) == stale

    async def both():
        async with hosted_session(app, "token-a") as session:
            await run(session, "agent-a")
        path = tmp_path / "stdio.db"
        with Store(path) as store:
            _start(store)
        params = StdioServerParameters(command=sys.executable, args=["-m", "labfactory", "--db", str(path), "serve"])
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                await run(session, "Bench worker")

    asyncio.run(both())


def test_tools_are_listed_on_both_transports(hosted, tmp_path):
    app, _, _ = hosted

    async def run():
        async with hosted_session(app, "token-a") as session:
            assert NAMES <= {t.name for t in (await session.list_tools()).tools}
        params = StdioServerParameters(command=sys.executable,
                                       args=["-m", "labfactory", "--db", str(tmp_path / "s.db"), "serve"])
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                assert NAMES <= {t.name for t in (await session.list_tools()).tools}

    asyncio.run(run())


def test_existing_tools_still_raise_context_errors(store, monkeypatch):
    from labfactory.context import ContextError
    from labfactory.workorders import WorkOrders as Orders
    order_id = _start(store)

    def bad(*_args, **_kwargs):
        raise ContextError("x")
    monkeypatch.setattr(Orders, "pinned_context", bad)
    with pytest.raises(ContextError):
        AgentTools(store).get_work_order_context(order_id)


def test_a_second_agent_cannot_submit_or_fail_another_agents_claim(store):
    order_id = _start(store)
    first, second = AgentTools(store), AgentTools(store)
    job = first.claim_procedure_draft("agent-a")["job"]
    outcome = source_drafter.author(*_rebuilt(job))
    refused = second.submit_procedure_draft("agent-b", order_id, job["token"], outcome)
    assert refused == {"error": "This draft is held by another worker."}
    assert _submission(store, order_id) is None
    held = {"state": "running", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    assert second.fail_procedure_draft("agent-b", order_id, job["token"], "sabotage") == held
    assert source_drafter.job_state(store, order_id) == held
    done = first.submit_procedure_draft("agent-a", order_id, job["token"], outcome)
    assert done["work_order_id"] == order_id and _submission(store, order_id) is not None


def test_the_claimant_can_fail_its_own_claim(store):
    order_id = _start(store)
    job = AgentTools(store).claim_procedure_draft("agent-a")["job"]
    state = AgentTools(store).fail_procedure_draft("agent-a", order_id, job["token"], "boom")
    assert state["attempts"] == 1 and state["error"] == "boom"


def test_the_claimant_is_recorded_on_a_claim_and_kept_after_the_commit(store):
    order_id = _start(store)
    assert first_draft.detail(store, order_id)["drafted_by"] is None
    job = AgentTools(store).claim_procedure_draft("agent-a")["job"]
    row = store.connection.execute("SELECT worker, claimed_at FROM procedure_author_claims WHERE work_order_id=?",
                                   (order_id,)).fetchone()
    assert row["worker"] == "agent-a" and row["claimed_at"] > 0
    assert first_draft.detail(store, order_id)["drafted_by"] == "agent-a"
    AgentTools(store).submit_procedure_draft("agent-a", order_id, job["token"],
                                             source_drafter.author(*_rebuilt(job)))
    detail = first_draft.detail(store, order_id)
    assert detail["state"] != "drafting" and detail["drafted_by"] == "agent-a"
    assert store.connection.execute("SELECT COUNT(*) FROM procedure_author_claims").fetchone()[0] == 1


def test_a_later_claim_replaces_the_claimant(store):
    order_id = _start(store)
    AgentTools(store).claim_procedure_draft("agent-a")
    store.connection.execute("UPDATE procedure_author_jobs SET expires=unixepoch()-10 WHERE work_order_id=?",
                             (order_id,))
    job = AgentTools(store).claim_procedure_draft("agent-b")["job"]
    assert first_draft.detail(store, order_id)["drafted_by"] == "agent-b"
    outcome = source_drafter.author(*_rebuilt(job))
    assert AgentTools(store).submit_procedure_draft("agent-a", order_id, job["token"], outcome) == \
        {"error": "This draft is held by another worker."}
    assert "error" not in AgentTools(store).submit_procedure_draft("agent-b", order_id, job["token"], outcome)


def test_the_in_process_path_names_no_worker_and_still_works(store):
    order_id = _start(store)
    job = source_drafter.claim(store)
    assert first_draft.detail(store, order_id)["drafted_by"] is None
    source_drafter.commit(store, order_id, job["token"], source_drafter.author(*_rebuilt(job)))
    assert first_draft.detail(store, order_id)["drafted_by"] is None


def test_hosted_submit_applies_the_artifact_limits(hosted):
    app, path, order_id = hosted

    async def run():
        async with hosted_session(app, "token-a") as session:
            job = (await call(session, "claim_procedure_draft", {"worker": "agent-a"}))["job"]
            outcome = source_drafter.author(*_rebuilt(job))
            args = {"worker": "agent-a", "work_order_id": order_id, "token": job["token"]}
            too_long = {**outcome, "candidate": {"steps": [{"text": "x"}] * 257}}
            assert await call(session, "submit_procedure_draft", {**args, "outcome": too_long}) == \
                {"error": "hosted artifacts can contain at most 256 steps"}
            wide = {"instrument_id": "i" * 257, "command": "c", "settings": []}
            long_name = {**outcome, "candidate": {"steps": [{"text": "x", "action": wide}]}}
            assert await call(session, "submit_procedure_draft", {**args, "outcome": long_name}) == \
                {"error": "instrument_id can contain at most 256 characters"}
            with Store(path) as store:
                assert _submission(store, order_id) is None
                assert source_drafter.job_state(store, order_id)["state"] == "running"
            assert "error" not in await call(session, "submit_procedure_draft", {**args, "outcome": outcome})

    asyncio.run(run())
