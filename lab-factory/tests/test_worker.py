import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
from pathlib import Path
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


def start_draft(store):
    data = {**json.loads(FIXTURE.read_text()), "request_id": "filter-comparison"}
    return first_draft.start(store, "Reviewer", data)["order"]["id"]


def run(coroutine):
    return asyncio.run(coroutine)


def job_state(store, order_id):
    return source_drafter.job_state(store, order_id)


def test_draft_step_authors_and_submits(store):
    order_id = start_draft(store)
    assert run(worker.draft_step(Session(store), "Bench worker")) is True
    assert WorkOrders(store).submission(order_id) is not None


def test_draft_step_returns_false_without_work(store):
    session = Session(store)
    assert run(worker.draft_step(session, "Bench worker")) is False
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
    assert run(worker.draft_step(Session(store), "Bench worker")) is True
    state = job_state(store, order_id)
    assert state["attempts"] == 1 and state["error"] == "no model" and state["state"] == "queued"
    assert WorkOrders(store).submission(order_id) is None


def test_a_refused_submit_counts_the_attempt_and_does_not_crash(store, monkeypatch):
    order_id = start_draft(store)
    real = source_drafter.author
    monkeypatch.setattr(source_drafter, "author", lambda *a: {**real(*a), "candidate": {"steps": []}})
    assert run(worker.draft_step(Session(store), "Bench worker")) is True
    state = job_state(store, order_id)
    assert state["attempts"] == 1 and state["error"].startswith("The draft failed verification")
    assert WorkOrders(store).submission(order_id) is None


def test_three_failed_drafts_are_not_claimed_again(store, monkeypatch):
    order_id = start_draft(store)

    def unavailable(lab, exp, context):
        raise source_drafter.DraftUnavailable("no model")

    monkeypatch.setattr(source_drafter, "author", unavailable)
    session = Session(store)
    assert [run(worker.draft_step(session, "Bench worker")) for _ in range(4)] == [True, True, True, False]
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
    assert run(worker.run("http://127.0.0.1:1/mcp", "secret-token", "Author", once=True)) is None
    err = capsys.readouterr().err
    assert err.startswith("Worker:") and "connection refused" in err and "secret-token" not in err


def test_run_sleeps_only_when_idle_and_stops_on_request(store, monkeypatch):
    start_draft(store)

    @asynccontextmanager
    async def connect(url, token):
        yield Session(store)

    sleeps, cycles = [], []
    real = worker.draft_step

    async def counted(session, name):
        cycles.append(1)
        return await real(session, name)

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(worker, "draft_step", counted)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    run(worker.run("http://127.0.0.1:1/mcp", "token", "Author", interval=7, stop=lambda: len(cycles) >= 3))
    assert len(cycles) == 3 and sleeps == [7, 7]
    assert workers.active(store)[0]["worker"] == "Author"


def test_run_survives_an_error_inside_a_cycle(monkeypatch, capsys):
    @asynccontextmanager
    async def connect(url, token):
        yield None

    async def broken(session, name):
        raise RuntimeError("claim_procedure_draft failed")

    monkeypatch.setattr(tabular_worker, "connect", connect)
    monkeypatch.setattr(worker, "draft_step", broken)
    run(worker.run("http://127.0.0.1:1/mcp", "token", "Author", once=True))
    assert "claim_procedure_draft failed" in capsys.readouterr().err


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
