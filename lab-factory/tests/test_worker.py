import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import math
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from labfactory import analysis_requests as ar, first_draft, source_drafter, tabular_worker, worker, workers
from labfactory.agent import AgentTools
from labfactory.cli import main as cli_main
from labfactory.context import experiment_from_dict, lab_from_dict
from labfactory.procedure_drafts import passages
from labfactory.workorders import WorkOrders

FIXTURE = Path(__file__).parent / "fixtures" / "procedure_drafts" / "filters.json"
QUESTION = {"question": "Which alignment?", "summary": "Read the manual.", "html": ""}


class Session:
    """Answers MCP calls from an in-memory AgentTools in the shape tabular_worker._call reads."""

    def __init__(self, store):
        self.tools, self.calls = AgentTools(store), []

    async def call_tool(self, name, args):
        self.calls.append(name)
        result = getattr(self.tools, name)(**args)
        items = result if isinstance(result, list) else [result]
        return SimpleNamespace(isError=False, content=[SimpleNamespace(text=json.dumps(i)) for i in items])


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


def start_draft(store, name="filter-comparison"):
    data = {**json.loads(FIXTURE.read_text()), "request_id": name}
    return first_draft.start(store, "Reviewer", data)["order"]["id"]


def run(coroutine):
    return asyncio.run(coroutine)


def job_state(store, order_id):
    return source_drafter.job_state(store, order_id)


def test_draft_step_authors_and_submits(store):
    order_id = start_draft(store)
    assert run(worker.draft_step(Session(store), "Bench worker")) == "submitted"
    assert WorkOrders(store).submission(order_id) is not None


def test_draft_step_returns_idle_without_work(store):
    session = Session(store)
    assert run(worker.draft_step(session, "Bench worker")) == "idle"
    assert session.calls == ["claim_procedure_draft"]


def test_draft_step_rebuilds_the_pinned_lab_and_experiment(store, monkeypatch):
    order_id = start_draft(store)
    seen = []
    real = source_drafter.author
    monkeypatch.setattr(source_drafter, "author", lambda lab, exp, context: seen.append((lab, exp)) or real(lab, exp, context))
    run(worker.draft_step(Session(store), "Bench worker"))
    pinned = WorkOrders(store).pinned_context(order_id)
    assert seen == [pinned]


def test_worker_reports_a_failed_draft_and_moves_on(store, monkeypatch):
    order_id = start_draft(store)

    def unavailable(lab, exp, context):
        raise source_drafter.DraftUnavailable("no model")

    monkeypatch.setattr(source_drafter, "author", unavailable)
    assert run(worker.draft_step(Session(store), "Bench worker")) == "failed"
    state = job_state(store, order_id)
    assert state["attempts"] == 1 and state["error"] == "no model" and state["state"] == "queued"
    assert WorkOrders(store).submission(order_id) is None


def test_a_refused_submit_counts_the_attempt_and_does_not_crash(store, monkeypatch):
    order_id = start_draft(store)
    real = source_drafter.author
    monkeypatch.setattr(source_drafter, "author", lambda *a: {**real(*a), "candidate": {"steps": []}})
    assert run(worker.draft_step(Session(store), "Bench worker")) == "failed"
    state = job_state(store, order_id)
    assert state["attempts"] == 1 and state["error"].startswith("The draft failed verification")
    assert WorkOrders(store).submission(order_id) is None


def test_three_failed_drafts_are_not_claimed_again(store, monkeypatch):
    order_id = start_draft(store)
    monkeypatch.setattr(source_drafter, "RETRY_AFTER", 0)  # this test is about the attempt limit, not the spacing

    def unavailable(lab, exp, context):
        raise source_drafter.DraftUnavailable("no model")

    monkeypatch.setattr(source_drafter, "author", unavailable)
    session = Session(store)
    assert [run(worker.draft_step(session, "Bench worker")) for _ in range(4)] == ["failed"] * 3 + ["idle"]
    assert job_state(store, order_id)["state"] == "failed"


def test_draft_failures_are_logged_without_the_token(store, monkeypatch, capsys):
    start_draft(store)
    monkeypatch.setattr(source_drafter, "author", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    run(worker.draft_step(Session(store), "Bench worker"))
    err = capsys.readouterr().err
    assert "Worker:" in err and "boom" in err
    assert all(line.startswith("Worker:") for line in err.splitlines())


def test_analysis_step_skips_a_job_after_three_failures(monkeypatch):
    processed = []

    async def candidates(session, name):
        return ["WO-1", "WO-2"]

    async def process(session, order_id, name):
        processed.append(order_id)
        if order_id == "WO-1":
            raise RuntimeError("bad order")
        return True

    monkeypatch.setattr(tabular_worker, "candidates", candidates)
    monkeypatch.setattr(tabular_worker, "process", process)
    failures = {}
    for count in (1, 2, 3):
        assert run(worker.analysis_step(None, "Author", failures)) is False
        assert failures == {"WO-1": count}
    assert run(worker.analysis_step(None, "Author", failures)) is True
    assert processed == ["WO-1"] * 3 + ["WO-2"]


def test_analysis_step_moves_past_an_order_with_nothing_to_do(monkeypatch):
    async def candidates(session, name):
        return ["WO-1", "WO-2"]

    async def process(session, order_id, name):
        return order_id == "WO-2"

    monkeypatch.setattr(tabular_worker, "candidates", candidates)
    monkeypatch.setattr(tabular_worker, "process", process)
    assert run(worker.analysis_step(None, "Author", {})) is True


@pytest.fixture
def request_key(store, uvvis_lab_dict, b12_experiment_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    store.put_experiment(experiment_from_dict(b12_experiment_dict))
    data = {"request_id": str(uuid4()), "project": {"experiment_id": b12_experiment_dict["id"]},
            "objective": "Build an offline analysis app."}
    return ar.create(store, "reviewer", data, ar.APP_PREFIX)["id"]


def expire(store, key):
    with store.transaction() as db:
        db.execute("UPDATE analysis_claims SET expires=unixepoch()-1 WHERE request_id=?", (key,))


def test_candidates_include_stale_claims(store, request_key):
    session = Session(store)
    assert run(tabular_worker.candidates(session, "B")) == [request_key]
    ar.claim(store, request_key, "A")
    assert run(tabular_worker.candidates(session, "B")) == []
    assert run(tabular_worker.candidates(session, "A")) == [request_key]
    expire(store, request_key)
    assert run(tabular_worker.candidates(session, "B")) == [request_key]


def test_a_stale_request_is_claimed_and_a_live_one_is_not(store, request_key, monkeypatch):
    monkeypatch.setattr(tabular_worker, "generate_app", lambda context, feedback=None: QUESTION)
    session = Session(store)
    ar.claim(store, request_key, "A")
    assert run(tabular_worker.process(session, request_key, "B")) is False
    assert "claim_work_order" not in session.calls and ar.detail(store, request_key)["worker"] == "A"
    expire(store, request_key)
    assert run(tabular_worker.process(session, request_key, "B")) is True
    detail = ar.detail(store, request_key)
    assert detail["worker"] == "B" and detail["status"] == "needs_input"


def test_once_behaves_as_before(store, request_key, monkeypatch):
    @asynccontextmanager
    async def connect(url, token):
        yield Session(store)

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(tabular_worker, "generate_app", lambda context, feedback=None: QUESTION)
    assert run(tabular_worker.once("http://127.0.0.1/mcp", "token", "Author")) is True
    assert ar.detail(store, request_key)["status"] == "needs_input"
    assert run(tabular_worker.once("http://127.0.0.1/mcp", "token", "Author")) is False


@pytest.mark.parametrize("url", ["http://lab.example/mcp", "https://user:pw@lab.example/mcp", "https://lab.example/mcp?x=1"])
def test_connect_rejects_an_unsafe_endpoint(url):
    async def enter():
        async with tabular_worker.connect(url, "token"):
            pass

    with pytest.raises(ValueError, match="HTTPS"):
        run(enter())


def test_run_once_survives_a_connection_error(monkeypatch, capsys):
    @asynccontextmanager
    async def connect(url, token):
        raise OSError("connection refused")
        yield

    monkeypatch.setattr(tabular_worker, "connect", connect)
    assert run(worker.run("http://127.0.0.1:1/mcp", "secret-token", "Author", once=True, ready=lambda: True)) is None
    err = capsys.readouterr().err
    assert err.startswith("Worker:") and "connection refused" in err and "secret-token" not in err


def test_run_sleeps_only_when_idle_and_stops_on_request(store, monkeypatch):
    start_draft(store)

    @asynccontextmanager
    async def connect(url, token):
        yield Session(store)

    sleeps, cycles = [], []
    real = worker.draft_step

    async def counted(session, name, reconnect=None):
        cycles.append(1)
        return await real(session, name, reconnect)

    real_sleep = asyncio.sleep

    async def sleep(seconds):
        if seconds == worker.CHECK_IN_EVERY:
            await real_sleep(3600)  # the check-in task waits here until run cancels it
        else:
            sleeps.append(seconds)

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(worker, "draft_step", counted)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    run(worker.run("http://127.0.0.1:1/mcp", "token", "Author", interval=7, stop=lambda: len(cycles) >= 3,
                   ready=lambda: True))
    assert len(cycles) == 3 and sleeps == [7, 7]
    assert workers.active(store)[0]["worker"] == "Author"


def test_run_survives_an_error_inside_a_cycle(monkeypatch, capsys):
    @asynccontextmanager
    async def connect(url, token):
        yield None

    async def broken(session, name, reconnect=None):
        raise RuntimeError("claim_procedure_draft failed")

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(worker, "draft_step", broken)
    run(worker.run("http://127.0.0.1:1/mcp", "token", "Author", once=True, ready=lambda: True))
    assert "claim_procedure_draft failed" in capsys.readouterr().err


class Flaky(Session):
    """A session whose named tools raise a transport error for the first `fail[name]` calls."""

    def __init__(self, store, **fail):
        super().__init__(store)
        self.fail = fail

    async def call_tool(self, name, args):
        if self.fail.get(name, 0) > 0:
            self.fail[name] -= 1
            self.calls.append(name)
            raise OSError("connection reset")
        return await super().call_tool(name, args)


def reconnecting(*sessions):
    """A reconnect callable that hands out the given sessions in turn and records how often it was used."""
    queue, opened = list(sessions), []

    @asynccontextmanager
    async def connect():
        opened.append(1)
        yield queue.pop(0)

    connect.opened = opened
    return connect


@pytest.fixture
def delays(monkeypatch):
    waited = []

    async def sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    return waited


def count_authoring(monkeypatch):
    authored, real = [], source_drafter.author
    monkeypatch.setattr(source_drafter, "author", lambda *a: authored.append(1) or real(*a))
    return authored


def test_a_dropped_submit_is_retried_on_a_fresh_session_and_authors_once(store, monkeypatch, delays):
    order_id = start_draft(store)
    authored = count_authoring(monkeypatch)
    fresh = Session(store)
    reconnect = reconnecting(fresh)
    assert run(worker.draft_step(Flaky(store, submit_procedure_draft=1), "Bench worker", reconnect)) == "submitted"
    assert WorkOrders(store).submission(order_id) is not None
    assert authored == [1] and fresh.calls == ["submit_procedure_draft"] and delays == [2]


def test_a_refused_submit_is_not_retried(store, monkeypatch, delays):
    order_id = start_draft(store)
    real = source_drafter.author
    monkeypatch.setattr(source_drafter, "author", lambda *a: {**real(*a), "candidate": {"steps": []}})
    reconnect = reconnecting()
    assert run(worker.draft_step(Session(store), "Bench worker", reconnect)) == "failed"
    assert reconnect.opened == [] and delays == []
    state = job_state(store, order_id)
    assert state["attempts"] == 1 and WorkOrders(store).submission(order_id) is None


def test_a_submit_that_never_gets_through_counts_one_attempt(store, monkeypatch, delays, capsys):
    monkeypatch.setattr(source_drafter, "RETRY_AFTER", 0)  # the state is read at once; the spacing is not under test
    order_id = start_draft(store)
    authored = count_authoring(monkeypatch)
    first = Flaky(store, submit_procedure_draft=math.inf)
    later = [Flaky(store, submit_procedure_draft=math.inf), Flaky(store, submit_procedure_draft=math.inf)]
    reconnect = reconnecting(*later)
    assert run(worker.draft_step(first, "Bench worker", reconnect)) == "failed"
    assert delays == list(worker.RETRY_DELAYS) == [2, 10]
    assert authored == [1] and len(reconnect.opened) == 2
    assert first.calls.count("fail_procedure_draft") == 1
    assert all("fail_procedure_draft" not in s.calls for s in later)
    assert job_state(store, order_id) == {"state": "queued", "stage": "authoring", "attempts": 1, "retry_in": 0,
                                          "error": "The draft could not be delivered: OSError"}
    assert WorkOrders(store).submission(order_id) is None
    assert "secret" not in capsys.readouterr().err


def test_nothing_is_counted_when_the_site_cannot_be_reached_at_all(store, monkeypatch, delays, capsys):
    order_id = start_draft(store)
    down = dict(submit_procedure_draft=math.inf, fail_procedure_draft=math.inf)
    first, later = Flaky(store, **down), [Flaky(store, **down) for _ in range(4)]
    reconnect = reconnecting(*later)
    assert run(worker.draft_step(first, "Bench worker", reconnect)) == "failed"
    assert delays == [2, 10, 2, 10] and len(reconnect.opened) == 4
    assert job_state(store, order_id) == {"state": "running", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    assert f"could not report the failure of {order_id}" in capsys.readouterr().err


def test_without_reconnect_a_failed_delivery_is_tried_once(store, monkeypatch, delays):
    order_id = start_draft(store)
    session = Flaky(store, submit_procedure_draft=math.inf)
    assert run(worker.draft_step(session, "Bench worker")) == "failed"
    assert delays == [] and session.calls.count("submit_procedure_draft") == 1
    assert session.calls.count("fail_procedure_draft") == 1
    assert job_state(store, order_id)["attempts"] == 1


def test_a_dropped_failure_report_is_retried_on_a_fresh_session(store, monkeypatch, delays):
    order_id = start_draft(store)
    monkeypatch.setattr(source_drafter, "author", lambda *a: (_ for _ in ()).throw(RuntimeError("no model")))
    fresh = Session(store)
    assert run(worker.draft_step(Flaky(store, fail_procedure_draft=1), "Bench worker", reconnecting(fresh))) == "failed"
    assert fresh.calls == ["fail_procedure_draft"] and delays == [2]
    state = job_state(store, order_id)
    assert state["attempts"] == 1 and state["error"] == "no model"


def test_a_refusal_is_a_runtime_error_and_a_tool_error_is_not_one_of_its_kind():
    def reply(**fields):
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(fields))], **{"isError": False})

    class Fixed:
        def __init__(self, response):
            self.response = response

        async def call_tool(self, name, args):
            return self.response

    with pytest.raises(tabular_worker.Refused, match="submit_procedure_draft: nope") as caught:
        run(tabular_worker._call(Fixed(reply(error="nope")), "submit_procedure_draft", {}))
    assert isinstance(caught.value, RuntimeError)
    failed = SimpleNamespace(isError=True, content=[])
    with pytest.raises(RuntimeError) as caught:
        run(tabular_worker._call(Fixed(failed), "claim_procedure_draft", {}))
    assert not isinstance(caught.value, tabular_worker.Refused)


def test_a_tool_that_returns_no_content_gives_none():
    class Empty:
        async def call_tool(self, name, args):
            return SimpleNamespace(isError=False, content=[])

    assert run(tabular_worker._call(Empty(), "fail_procedure_draft", {})) is None
    assert run(tabular_worker._call(Empty(), "list_work_orders", {})) == []


def test_run_checks_in_while_a_draft_is_being_authored(store, monkeypatch):
    start_draft(store)
    started, release, sessions = threading.Event(), threading.Event(), []
    real_sleep, real_author = asyncio.sleep, source_drafter.author

    def slow_author(lab, exp, context):
        started.set()
        assert release.wait(10)
        return real_author(lab, exp, context)

    @asynccontextmanager
    async def connect(url, token):
        sessions.append(Session(store))
        yield sessions[-1]

    async def sleep(seconds):
        await real_sleep(0.01)

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(source_drafter, "author", slow_author)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)

    async def scenario():
        finished = []
        task = asyncio.create_task(worker.run("http://127.0.0.1:1/mcp", "token", "Author", stop=lambda: bool(finished),
                                              ready=lambda: True))
        try:
            while not started.is_set():
                await real_sleep(0.01)
            with store.transaction() as db:
                db.execute("UPDATE worker_heartbeats SET seen_at = unixepoch() - 400")
            assert not workers.any_active(store)
            for _ in range(300):
                if workers.any_active(store):
                    break
                await real_sleep(0.01)
            assert workers.any_active(store)
            claims = sum(s.calls.count("claim_procedure_draft") for s in sessions)
            assert claims == 1 and ["worker_check_in"] in [s.calls for s in sessions]
        finally:
            release.set()
            finished.append(1)
            await task

    run(scenario())


def test_a_failing_check_in_is_logged_and_does_not_stop_the_loop(store, monkeypatch, capsys):
    class Failing(Session):
        async def call_tool(self, name, args):
            if name == "worker_check_in":
                attempts.append(1)
                raise OSError("dropped")
            return await super().call_tool(name, args)

    @asynccontextmanager
    async def connect(url, token):
        yield Failing(store)

    attempts, cycles, real_sleep = [], [], asyncio.sleep
    real = worker.draft_step

    async def counted(session, name, reconnect=None):
        cycles.append(1)
        return await real(session, name, reconnect)

    async def sleep(seconds):
        await real_sleep(0.01)

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(worker, "draft_step", counted)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    deadline = time.monotonic() + 5
    run(worker.run("http://127.0.0.1:1/mcp", "token", "Author",
                   stop=lambda: len(attempts) >= 2 and len(cycles) >= 3 or time.monotonic() > deadline,
                   ready=lambda: True))
    err = capsys.readouterr().err
    assert len(attempts) >= 2 and len(cycles) >= 3
    assert "check-in" in err and "dropped" in err and "token" not in err.replace("check-in", "")


def test_run_without_a_loop_starts_no_check_in(store, monkeypatch):
    session = Session(store)

    @asynccontextmanager
    async def connect(url, token):
        yield session

    monkeypatch.setattr(tabular_worker, "connect", connect)
    run(worker.run("http://127.0.0.1:1/mcp", "token", "Author", once=True, ready=lambda: True))
    assert "worker_check_in" not in session.calls


def test_a_failing_draft_step_does_not_skip_the_analysis_step(monkeypatch, capsys):
    @asynccontextmanager
    async def connect(url, token):
        yield None

    ran = []

    async def broken(session, name, reconnect=None):
        raise RuntimeError("draft claim failed")

    async def analysis(session, name, failures):
        ran.append(1)
        return False

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(worker, "draft_step", broken)
    monkeypatch.setattr(worker, "analysis_step", analysis)
    run(worker.run("http://127.0.0.1:1/mcp", "token", "Author", once=True, ready=lambda: True))
    assert ran == [1] and "draft claim failed" in capsys.readouterr().err


def test_main_requires_a_token(monkeypatch):
    monkeypatch.delenv("LAB_FACTORY_AGENT_TOKEN", raising=False)
    with pytest.raises(SystemExit) as exit:
        worker.main(["--url", "https://lab.example/mcp", "--worker", "Author"])
    assert exit.value.code == 2


def test_main_runs_with_a_token_file(monkeypatch, tmp_path):
    token = tmp_path / "token"
    token.write_text("secret\n")
    seen = {}

    async def fake_run(url, token, name, *, interval, once, stop=None):
        seen.update(url=url, token=token, name=name, interval=interval, once=once)

    monkeypatch.setattr(worker, "run", fake_run)
    assert worker.main(["--url", "https://lab.example/mcp", "--worker", "Author", "--token-file", str(token),
                        "--interval", "20", "--once"]) == 0
    assert seen == {"url": "https://lab.example/mcp", "token": "secret", "name": "Author", "interval": 20.0, "once": True}


def test_main_rejects_an_unsafe_url(monkeypatch):
    monkeypatch.setenv("LAB_FACTORY_AGENT_TOKEN", "secret")
    with pytest.raises(SystemExit) as exit:
        worker.main(["--url", "http://lab.example/mcp", "--worker", "Author"])
    assert exit.value.code == 2


def test_cli_has_a_worker_subcommand(capsys):
    with pytest.raises(SystemExit) as exit:
        cli_main(["worker", "--help"])
    assert exit.value.code == 0
    assert "--token-file" in capsys.readouterr().out


@pytest.mark.parametrize("rest", [["worker"], ["worker", "--url", "https://lab.example/mcp"]])
def test_cli_worker_after_a_global_option_is_a_usage_error(rest, tmp_path, capsys):
    with pytest.raises(SystemExit) as exit:
        cli_main(["--db", str(tmp_path / "x.db"), *rest])
    assert exit.value.code == 2
    assert "Put worker first: labfactory worker --url … (see labfactory worker --help)." in capsys.readouterr().err


def test_cli_still_rejects_unknown_arguments(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit:
        cli_main(["--db", str(tmp_path / "x.db"), "wo", "list", "--bogus"])
    assert exit.value.code == 2 and "unrecognized arguments: --bogus" in capsys.readouterr().err


@pytest.fixture
def launcher():
    path = Path(__file__).resolve().parents[1] / "scripts" / "serve_portal.py"
    spec = importlib.util.spec_from_file_location("serve_portal_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("flags, expected", [([], False), (["--worker"], True), (["--drift-worker"], True)])
def test_launcher_accepts_worker_and_its_old_alias(launcher, flags, expected):
    args = launcher.build_parser().parse_args(["--temporary", "--port", "4196", *flags])
    assert args.worker is expected and args.port == 4196 and args.temporary


def test_launcher_starts_a_worker_only_when_requested_and_signed_in(launcher, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(source_drafter, "cli_signed_in", lambda: calls.append(1) or False)
    assert launcher.worker_wanted(False) is False and calls == []
    assert launcher.worker_wanted(True) is False
    assert capsys.readouterr().out == "No Codex CLI found: queued work waits for a worker.\n"
    monkeypatch.setattr(source_drafter, "cli_signed_in", lambda: True)
    assert launcher.worker_wanted(True) is True and capsys.readouterr().out == ""


def test_launcher_without_worker_serves_as_before(launcher, monkeypatch, tmp_path):
    served = []
    for key in ("LABFACTORY_LOCAL_DB", "LABFACTORY_PUBLIC_REVIEW", "LABFACTORY_AGENTS", "VERCEL", "VERCEL_ENV"):
        monkeypatch.setenv(key, "restored")  # serve() rewrites these; the monkeypatch puts them back
    monkeypatch.setattr(launcher.uvicorn, "run", lambda app, **kw: served.append((app, kw)))
    monkeypatch.setattr(launcher.asyncio, "run", lambda *a: pytest.fail("worker server started"))
    monkeypatch.setattr(source_drafter, "cli_signed_in", lambda: pytest.fail("CLI checked"))
    launcher.serve(tmp_path / "portal.sqlite3", 4196)
    assert served == [(launcher.local_application, {"host": "127.0.0.1", "port": 4196})]


class FakeServer:
    """A uvicorn.Server stand-in that is up at once and serves for a moment."""

    def __init__(self, config):
        self.started, self.should_exit = True, False

    async def serve(self):
        await asyncio.sleep(0.05)


@pytest.mark.parametrize("failure, printed", [
    (RuntimeError("boom"), "Local worker stopped: RuntimeError: boom\n"), (None, "")])
def test_launcher_says_when_its_worker_task_dies(launcher, monkeypatch, capsys, failure, printed):
    async def finished(*a, **kw):
        if failure:
            raise failure
        await asyncio.sleep(3600)  # still running when the server stops; cancelled quietly

    monkeypatch.setenv("LABFACTORY_AGENTS", "{}")
    monkeypatch.setattr(launcher.uvicorn, "Config", lambda *a, **kw: None)
    monkeypatch.setattr(launcher.uvicorn, "Server", FakeServer)
    monkeypatch.setattr(worker, "run", finished)
    run(launcher.serve_with_worker(4196))
    assert capsys.readouterr().out == printed


@pytest.fixture
def clock(monkeypatch):
    """A fake clock: the loop's sleeps advance it, the check-in task waits for it, and nothing really waits."""
    real_sleep = asyncio.sleep
    now = SimpleNamespace(value=0.0, slept=[])

    async def sleep(seconds):
        if asyncio.current_task().get_coro().__name__ == "_check_in":
            target = now.value + seconds
            while now.value < target:
                await real_sleep(0)
            return
        now.slept.append(seconds)
        now.value += seconds
        await real_sleep(0)

    monkeypatch.setattr(worker, "_now", lambda: now.value)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    return now


@pytest.fixture
def sessions(store, monkeypatch):
    """Every session the worker opens, in order; tool calls are recorded on each."""
    opened = []

    @asynccontextmanager
    async def connect(url, token):
        opened.append(Session(store))
        yield opened[-1]

    monkeypatch.setattr(tabular_worker, "connect", connect)
    return opened


def calls_of(sessions, name):
    return sum(s.calls.count(name) for s in sessions)


def spy_on_claims(monkeypatch, clock):
    """The time of every claim that handed out a job."""
    handed, real = [], source_drafter.claim

    def claim(*args, **kwargs):
        job = real(*args, **kwargs)
        if job is not None:
            handed.append(clock.value)
        return job

    monkeypatch.setattr(source_drafter, "claim", claim)
    return handed


def never_authors(monkeypatch):
    monkeypatch.setattr(source_drafter, "author", lambda *a: (_ for _ in ()).throw(
        source_drafter.DraftUnavailable("not signed in")))


def drive(**kwargs):
    return run(worker.run("http://127.0.0.1:1/mcp", "token", "Author", **kwargs))


def test_a_worker_that_cannot_draft_fails_each_draft_once_and_then_pauses(store, sessions, clock, monkeypatch, capsys):
    ids = [start_draft(store, f"request-{n}") for n in range(3)]
    never_authors(monkeypatch)
    handed = spy_on_claims(monkeypatch, clock)
    drive(interval=5, ready=lambda: True, stop=lambda: len(clock.slept) >= 20)
    assert len(handed) == 3 and calls_of(sessions, "claim_procedure_draft") == 3
    assert [job_state(store, i)["attempts"] for i in ids] == [1, 1, 1]
    assert [job_state(store, i)["state"] for i in ids] == ["queued"] * 3
    assert "3 drafts failed in a row; not claiming drafts for 10 minutes." in capsys.readouterr().err


def test_the_pause_ends_with_one_attempt_and_a_failure_pauses_again_at_once(store, sessions, clock, monkeypatch):
    for n in range(6):
        start_draft(store, f"request-{n}")
    monkeypatch.setattr(source_drafter, "RETRY_AFTER", 0)
    never_authors(monkeypatch)
    handed = spy_on_claims(monkeypatch, clock)
    drive(interval=5, ready=lambda: True, stop=lambda: clock.value >= 1300)
    assert len(handed) == 5
    assert handed[:3] == [0, 0, 0]
    assert 600 <= handed[3] < 610 and 1200 <= handed[4] < 1220


def test_a_success_between_failures_resets_the_count(store, sessions, clock, monkeypatch, capsys):
    ids = [start_draft(store, f"request-{n}") for n in range(6)]
    outcomes, real = [], source_drafter.author
    script = iter(["fail", "fail", "ok", "fail", "fail", "ok"])

    def author(lab, exp, context):
        if next(script) == "fail":
            raise source_drafter.DraftUnavailable("no model")
        return real(lab, exp, context)

    monkeypatch.setattr(source_drafter, "author", author)
    handed = spy_on_claims(monkeypatch, clock)
    drive(interval=5, ready=lambda: True, stop=lambda: len(handed) >= 6)
    assert len(handed) == 6 and clock.value == 0
    assert [WorkOrders(store).submission(i) is not None for i in ids] == [False, False, True, False, False, True]
    assert "not claiming drafts" not in capsys.readouterr().err


def test_a_paused_worker_sends_no_check_in_and_still_does_analysis(store, sessions, clock, monkeypatch):
    for n in range(3):
        start_draft(store, f"request-{n}")
    never_authors(monkeypatch)
    analysed = []

    async def analysis(session, name, failures):
        analysed.append(clock.value)
        return False

    monkeypatch.setattr(worker, "analysis_step", analysis)
    drive(interval=5, ready=lambda: True, stop=lambda: clock.value >= 400)
    assert calls_of(sessions, "worker_check_in") == 0
    assert calls_of(sessions, "claim_procedure_draft") == 3
    assert len(analysed) >= 80 and max(analysed) >= 390


def test_a_ready_worker_that_is_not_paused_checks_in(store, sessions, clock, monkeypatch):
    drive(interval=5, ready=lambda: True, stop=lambda: clock.value >= 130)
    assert calls_of(sessions, "worker_check_in") >= 2
    assert workers.any_active(store)


def test_a_worker_that_is_not_signed_in_does_nothing_until_it_is(store, sessions, clock, monkeypatch, capsys):
    order_id = start_draft(store)
    checks, signed_in = [], []

    def ready():
        checks.append(clock.value)
        return bool(signed_in)

    def stop():
        if clock.value >= 100 and not signed_in:
            assert sessions == [] and not workers.any_active(store)  # nothing claimed, nothing advertised
            signed_in.append(1)
        return WorkOrders(store).submission(order_id) is not None

    drive(interval=5, ready=ready, stop=stop)
    assert signed_in and workers.any_active(store)
    assert checks[0] == 0 and checks[:3] == [0, 60, 120]
    assert set(clock.slept) == {30}
    err = capsys.readouterr().err
    assert err.count("Codex CLI is not signed in; not claiming work.") == 1
    assert err.count("Codex CLI is signed in; claiming work.") == 1
    assert err.index("not signed in") < err.index("is signed in")
    assert WorkOrders(store).submission(order_id) is not None


def test_a_worker_that_is_not_signed_in_makes_no_tool_call_of_any_kind(store, sessions, clock, monkeypatch):
    order_id = start_draft(store)
    handed = spy_on_claims(monkeypatch, clock)
    drive(interval=5, ready=lambda: False, stop=lambda: clock.value >= 400)
    assert sessions == [] and handed == []
    assert not workers.any_active(store)
    assert job_state(store, order_id) == {"state": "queued", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    assert clock.slept and set(clock.slept) == {30}


def test_a_long_interval_is_kept_while_not_signed_in(store, sessions, clock):
    drive(interval=45, ready=lambda: False, stop=lambda: len(clock.slept) >= 2)
    assert clock.slept == [45, 45] and sessions == []


def test_once_without_a_sign_in_logs_and_returns(store, sessions, clock, capsys):
    start_draft(store)
    calls = []
    assert drive(once=True, ready=lambda: calls.append(1) or False) is None
    assert capsys.readouterr().err == "Worker: Codex CLI is not signed in; not claiming work.\n"
    assert sessions == [] and calls == [1] and clock.slept == []


def test_the_sign_in_check_runs_in_a_thread_and_is_reused_for_a_minute(store, sessions, clock):
    threads, checks = [], []

    def ready():
        threads.append(threading.current_thread())
        checks.append(clock.value)
        return True

    drive(interval=5, ready=ready, stop=lambda: clock.value >= 130)
    assert all(t is not threading.main_thread() for t in threads)
    assert checks == [0, 60, 120] and worker.READY_CHECK_EVERY == 60


def test_the_default_sign_in_check_is_the_codex_login_status(store, sessions, clock, monkeypatch):
    calls = []
    monkeypatch.setattr(source_drafter, "cli_signed_in", lambda: calls.append(1) or False)
    drive(once=True)
    assert calls == [1] and sessions == []
