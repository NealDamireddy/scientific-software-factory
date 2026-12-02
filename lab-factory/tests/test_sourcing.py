"""The server sourcing service: search and submit under a draft lease, and the tier decision."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from labfactory import library, method_sources, procedure_drafts, source_drafter, sourcing
from labfactory.context import experiment_from_dict, lab_from_dict
from labfactory.hosted_storage import run_store
from labfactory.method_sources import Candidate, SourceText

FIXTURE = Path(__file__).parent / "fixtures" / "procedure_drafts" / "filters.json"
WEB_URL = "https://methods.example/filters"


def _candidate(candidate_id, url=None):
    return Candidate(connector="fakedb", candidate_id=candidate_id, title=f"Method {candidate_id}",
                     url=url or f"https://fakedb.example/{candidate_id}", snippet="Transmittance method.",
                     licence="CC BY", venue="Fake Journal", year=2024, full_text=True)


class FakeDB:
    """A connector module stand-in: search hits by query and fetch results by candidate id."""

    NAME = "fakedb"
    KIND = "paper"

    def __init__(self):
        self.hits = {"filter transmittance": [_candidate("A1"), _candidate("A2")]}
        self.texts = {"A1": ("https://fakedb.example/A1", "Read each filter at 520 nm."),
                      "A2": ("https://fakedb.example/A2", "Blank the photometer first.")}
        self.broken = set()  # unreachable: a transport error, which may clear on retry
        self.gone = set()  # the database answers 404: retrying will not help
        self.fetched = []
        self.on_fetch = None

    def search(self, client, query, limit=8):
        return self.hits.get(query, [])[:limit]

    def fetch(self, client, candidate_id):
        self.fetched.append(candidate_id)
        if self.on_fetch:
            self.on_fetch()
        if candidate_id in self.broken:
            raise httpx.ConnectError("unreachable")
        if candidate_id in self.gone:
            request = httpx.Request("GET", f"https://fakedb.example/{candidate_id}")
            httpx.Response(404, request=request).raise_for_status()
        url, text = self.texts[candidate_id]
        return SourceText(connector=self.NAME, title=f"Method {candidate_id}", url=url, licence="CC BY",
                          kind=self.KIND, text=text, retrieved_at="2026-12-01T00:00:00Z")


def resolve(host, port, *args, **kwargs):
    ip = "10.0.0.5" if host == "internal.example" else "93.184.216.34"
    return [(2, 1, 6, "", (ip, port or 443))]


def web_client():
    def handler(request):
        if request.headers["host"] == "methods.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  content=b"<html><head><title>Filter  Transmittance Method</title></head>"
                                          b"<body><p>Filter transmittance method.</p></body></html>")
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "sourcing.sqlite"))
    monkeypatch.delenv("LABFACTORY_SOURCING", raising=False)
    monkeypatch.delenv("LABFACTORY_WEB_SOURCES", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    connector = FakeDB()
    monkeypatch.setattr(method_sources, "enabled", lambda: [connector])
    return connector


def _register(store):
    data = json.loads(FIXTURE.read_text())
    store.put_lab(lab_from_dict(data["lab"]))
    store.put_experiment(experiment_from_dict(data["experiment"], allow_unassigned=True), allow_unassigned=True)
    order = procedure_drafts.create(store, data["experiment"]["id"], "Reviewer")
    store.connection.execute(
        "INSERT INTO automatic_procedures(work_order_id,actor,request_id,request_digest,plan) VALUES (?,?,?,?,?)",
        (order.id, "Reviewer", "filters", "digest", "[]"))
    source_drafter.register(store, order.id, stage="sourcing")
    return order.id


@pytest.fixture
def job(db):
    order_id = run_store(_register, write=True)
    claimed = run_store(lambda s: source_drafter.claim(s, worker="W"), write=True)
    assert claimed["work_order_id"] == order_id
    return claimed


def _search(job, tier=2, **kwargs):
    kwargs.setdefault("resolve", resolve)
    return sourcing.search(run_store, "W", job["work_order_id"], job["token"], tier, **kwargs)


def _submit(job, tier, picks, **kwargs):
    kwargs.setdefault("resolve", resolve)
    return sourcing.submit(run_store, "W", job["work_order_id"], job["token"], tier, picks, **kwargs)


def _job_row(order_id):
    return run_store(lambda s: dict(s.connection.execute(
        "SELECT token, expires, stage, source_tier FROM procedure_author_jobs WHERE work_order_id=?",
        (order_id,)).fetchone()))


def _pins(order_id):
    return run_store(lambda s: library.pinned(s, order_id))


def test_search_caches_candidates_for_lease(job):
    found = _search(job, queries=["filter transmittance", "nothing here"])
    assert [c["candidate_id"] for c in found["candidates"]] == ["A1", "A2"]
    assert found["candidates"][0] == {"connector": "fakedb", "candidate_id": "A1", "title": "Method A1",
                                      "url": "https://fakedb.example/A1", "snippet": "Transmittance method.",
                                      "licence": "CC BY", "venue": "Fake Journal", "year": 2024, "full_text": True}
    rows = run_store(lambda s: [tuple(r) for r in s.connection.execute(
        "SELECT token, tier, candidate_id, connector FROM procedure_source_candidates ORDER BY candidate_id")])
    assert rows == [(job["token"], 2, "A1", "fakedb"), (job["token"], 2, "A2", "fakedb")]
    attempts = run_store(lambda s: [tuple(r) for r in s.connection.execute(
        "SELECT token, tier, attached FROM procedure_source_attempts")])
    assert attempts == [(job["token"], 2, 0)]
    assert "error" in sourcing.search(run_store, "W", job["work_order_id"], "stale", 2, queries=["x"])
    assert "error" in sourcing.search(run_store, "other", job["work_order_id"], job["token"], 2, queries=["x"])


def test_search_tier3_caches_only_urls_that_pass_the_guard(job):
    found = _search(job, tier=3, urls=[WEB_URL, "https://internal.example/x", "http://methods.example/"])
    digest = hashlib.sha256(WEB_URL.encode()).hexdigest()[:16]
    assert [(c["connector"], c["candidate_id"], c["url"]) for c in found["candidates"]] == [("web", digest, WEB_URL)]


def test_submit_rejects_uncached_pick(job, db):
    _search(job, queries=["filter transmittance"])
    assert _submit(job, 2, ["A1", "PMC999"]) == {"error": "Pick only candidates returned by search_method_sources."}
    assert _submit(job, 3, ["A1"]) == {"error": "Pick only candidates returned by search_method_sources."}
    assert db.fetched == [] and _pins(job["work_order_id"]) == []


def test_submit_attaches_and_moves_to_authoring(job):
    _search(job, queries=["filter transmittance"])
    result = _submit(job, 2, ["A1"])
    assert result == {"attached": 1, "stage": "authoring", "source_tier": 2}
    pins = _pins(job["work_order_id"])
    assert len(pins) == 1 and pins[0]["source_id"] == library.fetched_source_id("https://fakedb.example/A1")
    row = _job_row(job["work_order_id"])
    assert row["token"] is None and row["expires"] is None and row["source_tier"] == 2
    provenance = run_store(lambda s: tuple(s.connection.execute(
        "SELECT connector, licence, retrieved_at FROM library_provenance").fetchone()))
    assert provenance == ("fakedb", "CC BY", "2026-12-01T00:00:00Z")
    # The next claim authors with the fetched source pinned to the experiment.
    authoring = run_store(lambda s: source_drafter.claim(s, worker="W"), write=True)
    assert authoring["stage"] == "authoring" and authoring["source_tier"] == 2
    assert any(d["id"] == pins[0]["document_id"] for d in authoring["experiment"]["documents"])


def test_failed_download_is_skipped_not_fatal(job, db):
    _search(job, queries=["filter transmittance"])
    db.gone = {"A1", "A2"}
    assert _submit(job, 2, ["A1", "A2"]) == {"attached": 0, "stage": "sourcing", "source_tier": None}
    assert _pins(job["work_order_id"]) == []
    db.gone = {"A1"}
    assert _submit(job, 2, ["A1", "A2"]) == {"attached": 1, "stage": "authoring", "source_tier": 2}
    assert [p["title"] for p in _pins(job["work_order_id"])] == ["Method A2"]


def test_unreachable_downloads_fail_the_attempt_instead_of_moving_on(job, db, no_spacing):
    order_id = job["work_order_id"]
    _search(job, queries=["filter transmittance"])
    db.broken = {"A1"}
    db.gone = {"A2"}  # one pick gone for good does not hide that the other may come back
    assert _submit(job, 2, ["A1", "A2"]) == {"error": sourcing.DOWNLOAD_UNAVAILABLE}
    assert _pins(order_id) == []
    row = _job_row(order_id)
    assert row["stage"] == "sourcing" and row["source_tier"] is None and row["token"] == job["token"]
    # The worker reports the failure; the next claim searches again from the databases.
    run_store(lambda s: source_drafter.fail(s, order_id, job["token"], sourcing.DOWNLOAD_UNAVAILABLE, "W"),
              write=True)
    again = run_store(lambda s: source_drafter.claim(s, worker="W"), write=True)
    assert again["work_order_id"] == order_id and again["stage"] == "sourcing"
    db.broken = set()
    _search(again, queries=["filter transmittance"])
    assert _submit(again, 2, ["A1"]) == {"attached": 1, "stage": "authoring", "source_tier": 2}


def test_unreachable_web_pages_do_not_make_the_draft_unsourced(job):
    def busy_client():
        return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503)),
                            follow_redirects=False)
    _search(job, queries=["nothing here"])
    _submit(job, 2, [])
    found = _search(job, tier=3, urls=[WEB_URL])
    picks = [found["candidates"][0]["candidate_id"]]
    assert _submit(job, 3, picks, client_factory=busy_client) == {"error": sourcing.DOWNLOAD_UNAVAILABLE}
    row = _job_row(job["work_order_id"])
    assert row["stage"] == "sourcing" and row["source_tier"] is None


def test_blocked_web_pages_still_fall_through_to_unsourced(job):
    def blocked_client():
        return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(403)),
                            follow_redirects=False)
    _search(job, queries=["nothing here"])
    _submit(job, 2, [])
    found = _search(job, tier=3, urls=[WEB_URL])
    picks = [found["candidates"][0]["candidate_id"]]
    assert _submit(job, 3, picks, client_factory=blocked_client) == {
        "attached": 0, "stage": "authoring", "source_tier": 4}


@pytest.mark.parametrize("status", [429, 503])
def test_overloaded_database_fails_the_attempt(job, db, monkeypatch, status):
    def fetch(client, candidate_id):
        request = httpx.Request("GET", f"https://fakedb.example/{candidate_id}")
        httpx.Response(status, request=request).raise_for_status()
    monkeypatch.setattr(db, "fetch", fetch)
    _search(job, queries=["filter transmittance"])
    assert _submit(job, 2, ["A1"]) == {"error": sourcing.DOWNLOAD_UNAVAILABLE}


def test_duplicate_picks_attach_once(job, db):
    db.texts["A2"] = db.texts["A1"]
    _search(job, queries=["filter transmittance"])
    assert _submit(job, 2, ["A1", "A2", "A1"])["attached"] == 1
    source_id = library.fetched_source_id("https://fakedb.example/A1")
    entries = run_store(lambda s: s.connection.execute(
        "SELECT COUNT(*) FROM library_entries WHERE source_id=?", (source_id,)).fetchone()[0])
    assert entries == 1 and len(_pins(job["work_order_id"])) == 1


def test_web_pick_attaches_at_tier3(job):
    _search(job, queries=["nothing here"])
    assert _submit(job, 2, [])["source_tier"] is None
    found = _search(job, tier=3, urls=[WEB_URL])
    result = _submit(job, 3, [found["candidates"][0]["candidate_id"]], client_factory=web_client)
    assert result == {"attached": 1, "stage": "authoring", "source_tier": 3}
    entry = run_store(lambda s: dict(s.connection.execute(
        "SELECT kind, origin, title FROM library_entries").fetchone()))
    assert entry == {"kind": "note", "origin": WEB_URL, "title": "Filter Transmittance Method"}


def _input_kind(order_id):
    return run_store(lambda s: s.connection.execute(
        "SELECT input_kind FROM procedure_decision_evidence WHERE work_order_id=?", (order_id,)).fetchone()[0])


def test_tier4_only_after_tier2_and_tier3_empty(job):
    order_id = job["work_order_id"]
    assert _search(job, queries=["nothing here"]) == {"candidates": []}
    assert _submit(job, 2, []) == {"attached": 0, "stage": "sourcing", "source_tier": None}
    assert _job_row(order_id)["token"] == job["token"] and _input_kind(order_id) is None
    assert _search(job, tier=3, urls=["https://internal.example/x"]) == {"candidates": []}
    assert _submit(job, 3, []) == {"attached": 0, "stage": "authoring", "source_tier": 4}
    row = _job_row(order_id)
    assert row["source_tier"] == 4 and row["token"] is None
    assert _input_kind(order_id) == "unsourced"


def test_tier4_after_tier2_when_web_disabled(job, monkeypatch):
    monkeypatch.setenv("LABFACTORY_WEB_SOURCES", "0")
    assert "error" in _search(job, tier=3, urls=[WEB_URL])
    _search(job, queries=["nothing here"])
    assert _submit(job, 2, []) == {"attached": 0, "stage": "authoring", "source_tier": 4}
    assert _input_kind(job["work_order_id"]) == "unsourced"


class DownDB(FakeDB):
    NAME = "downdb"

    def search(self, client, query, limit=8):
        raise httpx.ConnectTimeout("down")


def _attempts():
    return run_store(lambda s: s.connection.execute("SELECT COUNT(*) FROM procedure_source_attempts").fetchone()[0])


def test_outage_does_not_record_tier2_attempt(job, monkeypatch, capsys):
    monkeypatch.setattr(method_sources, "enabled", lambda: [DownDB(), DownDB()])
    monkeypatch.setenv("LABFACTORY_WEB_SOURCES", "0")
    assert _search(job, queries=["filter transmittance"]) == {"error": "No source database could be reached."}
    assert _attempts() == 0
    assert run_store(lambda s: s.connection.execute(
        "SELECT COUNT(*) FROM procedure_source_candidates").fetchone()[0]) == 0
    assert _submit(job, 2, []) == {"error": "Search this tier with search_method_sources first."}
    row = _job_row(job["work_order_id"])
    assert row["source_tier"] is None and row["stage"] == "sourcing"
    logged = capsys.readouterr().err
    assert "downdb search failed: ConnectTimeout" in logged and "filter transmittance" not in logged


def test_search_failure_log_omits_query(job, db, monkeypatch, capsys):
    class ErrorDB(FakeDB):
        NAME = "errordb"

        def search(self, client, query, limit=8):
            request = httpx.Request("GET", "https://errordb.example/search", params={"query": query})
            httpx.Response(500, request=request).raise_for_status()  # its message carries the request URL
    monkeypatch.setattr(method_sources, "enabled", lambda: [ErrorDB(), db])
    _search(job, queries=["secret filter query"])
    logged = capsys.readouterr().err
    assert "errordb search failed: HTTPStatusError 500" in logged
    assert "secret" not in logged and "filter" not in logged


def test_partial_outage_still_searches(job, db, monkeypatch):
    monkeypatch.setattr(method_sources, "enabled", lambda: [DownDB(), db])
    found = _search(job, queries=["filter transmittance"])
    assert [c["candidate_id"] for c in found["candidates"]] == ["A1", "A2"]
    assert _attempts() == 1


def test_skipped_download_is_logged(job, db, capsys):
    _search(job, queries=["filter transmittance"])
    db.broken = {"A1"}
    assert _submit(job, 2, ["A1", "A2"])["attached"] == 1
    assert "skipped fakedb candidate A1: ConnectError" in capsys.readouterr().err


def test_submit_requires_a_search_at_that_tier(job):
    assert "error" in _submit(job, 2, [])
    _search(job, queries=["nothing here"])
    _submit(job, 2, [])
    assert "error" in _submit(job, 3, [])
    assert _job_row(job["work_order_id"])["source_tier"] is None


def test_failure_count_resets_when_sourcing_advances(job):
    order_id = job["work_order_id"]
    run_store(lambda s: source_drafter._count_failure(s, order_id, "model timeout"), write=True)
    _search(job, queries=["filter transmittance"])
    _submit(job, 2, ["A1"])
    assert run_store(lambda s: source_drafter.job_state(s, order_id)) == {
        "state": "queued", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}


def test_submit_after_lease_expiry_attaches_nothing(job, db):
    order_id = job["work_order_id"]
    _search(job, queries=["filter transmittance"])

    def expire():
        run_store(lambda s: s.connection.execute(
            "UPDATE procedure_author_jobs SET expires=unixepoch()-1 WHERE work_order_id=?", (order_id,)),
            write=True)
    db.on_fetch = expire
    assert "error" in _submit(job, 2, ["A1"])
    assert db.fetched == ["A1"]
    assert _pins(order_id) == []
    row = _job_row(order_id)
    assert row["stage"] == "sourcing" and row["source_tier"] is None
    assert run_store(lambda s: s.connection.execute("SELECT COUNT(*) FROM library_entries").fetchone()[0]) == 0


def test_submit_is_idempotent(job, db):
    _search(job, queries=["filter transmittance"])
    first = _submit(job, 2, ["A1"])
    assert _submit(job, 2, ["A1"]) == first == {"attached": 1, "stage": "authoring", "source_tier": 2}
    assert db.fetched == ["A1"] and len(_pins(job["work_order_id"])) == 1
    assert _submit(job, 2, ["A9"]) == {"error": "Pick only candidates returned by search_method_sources."}


def test_sourcing_disabled_when_not_local(monkeypatch, tmp_path):
    monkeypatch.delenv("LABFACTORY_LOCAL_DB", raising=False)
    monkeypatch.delenv("LABFACTORY_SOURCING", raising=False)
    assert sourcing.enabled() is False
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "x.sqlite"))
    assert sourcing.enabled() is True
    monkeypatch.setenv("LABFACTORY_SOURCING", "0")
    assert sourcing.enabled() is False
    monkeypatch.delenv("LABFACTORY_WEB_SOURCES", raising=False)
    assert sourcing.web_enabled() is True
    monkeypatch.setenv("LABFACTORY_WEB_SOURCES", "0")
    assert sourcing.web_enabled() is False


def test_claim_sourcing_job_returns_stage_and_objective(db, monkeypatch):
    def no_context(*_):
        raise AssertionError("sourcing must not build the authoring context")
    monkeypatch.setattr(source_drafter, "_context", no_context)
    order_id = run_store(_register, write=True)
    claimed = run_store(lambda s: source_drafter.claim(s, worker="W"), write=True)
    assert set(claimed) == {"work_order_id", "token", "stage", "context"}
    assert claimed["work_order_id"] == order_id and claimed["stage"] == "sourcing"
    assert claimed["context"] == {
        "objective": "Compare percent transmittance of glass filters A and B at the study wavelength.",
        "instrument_labels": ["Dual-channel transmission photometer"], "connectors": ["fakedb"], "web": True}
    json.dumps(claimed)
    state = run_store(lambda s: source_drafter.job_state(s, order_id))
    assert state["stage"] == "sourcing" and state["state"] == "running"
