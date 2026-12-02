"""Find, download and attach published method sources under a procedure draft's sourcing lease.

The worker's model only writes queries, proposes URLs and picks candidates. This module runs the
connectors, downloads text through the guarded fetcher, stores and pins it, and decides the tier.
Each call has three phases: a read that checks the lease, network calls with no store open, and a
short write that checks the lease again before recording anything.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from . import library, method_sources, source_drafter
from .method_sources import Candidate, SourceText, fetch
from .workorders import WorkOrders

MAX_QUERIES = 3
MAX_URLS = 3
MAX_PICKS = 3
WEB = "web"
UNKNOWN_PICK = "Pick only candidates returned by search_method_sources."
NOT_HELD = "This draft is no longer held by this worker."
UNREACHABLE = "No source database could be reached."
DOWNLOAD_UNAVAILABLE = "None of the picked sources could be downloaded right now."


def _log(message: str) -> None:
    print(f"Source finding: {message}", file=sys.stderr, flush=True)


def _failure(exc: Exception) -> str:
    """The exception type, and the status for an HTTP error. Never str(exc): request URLs carry the query."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"{type(exc).__name__} {exc.response.status_code}"
    return type(exc).__name__


def enabled() -> bool:
    """Source finding runs only in local workspaces, unless turned off."""
    return bool(os.environ.get("LABFACTORY_LOCAL_DB")) and os.environ.get("LABFACTORY_SOURCING") != "0"


def web_enabled() -> bool:
    """The server's switch for tier 3; the worker's own setting is not trusted."""
    return os.environ.get("LABFACTORY_WEB_SOURCES") != "0"


def connector_labels() -> list[str]:
    labels = {e["name"]: e["label"] for e in json.loads(method_sources.REGISTRY_PATH.read_text(encoding="utf-8"))}
    return [labels.get(module.NAME, module.NAME) for module in method_sources.enabled()]


def claim_context(store, order_id: str) -> dict:
    """What a worker needs to look for sources: the objective, instrument labels and enabled connectors."""
    order = WorkOrders(store).get(order_id)
    lab, _ = store.get_lab(order.lab_id, order.lab_revision)
    experiment, _ = store.get_experiment(order.experiment_id, order.experiment_revision)
    return {"objective": order.objective,
            "instrument_labels": [i.name for i in lab.instruments if i.id in experiment.instrument_ids],
            "connectors": connector_labels(), "web": web_enabled()}


def _lease_error(store, order_id, token, worker) -> str | None:
    row = store.connection.execute(
        "SELECT stage, expires >= unixepoch() AS live FROM procedure_author_jobs WHERE work_order_id=?",
        (order_id,)).fetchone()
    if row is None or not row["live"] or not source_drafter._held(store, order_id, token):
        return NOT_HELD
    if source_drafter._other_claimant(store, order_id, worker):
        return "This draft is held by another worker."
    if row["stage"] != "sourcing":
        return "This draft is not looking for sources."
    return None


def _strings(values) -> list[str] | None:
    """Distinct non-empty strings in order, or None when `values` is not a list of strings."""
    if values is None:
        return []
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        return None
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))


def _tier_error(tier) -> str | None:
    if tier not in (2, 3):
        return "Tier must be 2 (databases) or 3 (web)."
    if tier == 3 and not web_enabled():
        return "Web sources are turned off on this server."
    return None


def _first(items, key) -> list:
    unique = {}
    for item in items:
        unique.setdefault(key(item), item)
    return list(unique.values())


def _web_candidate(url: str) -> Candidate:
    return Candidate(connector=WEB, candidate_id=hashlib.sha256(url.encode()).hexdigest()[:16], title=url,
                     url=url, snippet="", licence=None, venue=urlsplit(url).hostname, year=None, full_text=True)


def _find(tier, queries, urls, client_factory, resolve) -> list[Candidate] | None:
    """The de-duplicated candidates, or None when no connector answered any tier 2 query."""
    found = []
    if tier == 2:
        answered = 0
        connectors = method_sources.enabled()
        with client_factory() as client:
            for query in queries:
                for connector in connectors:
                    try:
                        hits = connector.search(client, query)
                    except Exception as exc:
                        # One connector failing leaves the others' results. The query is not logged.
                        _log(f"{connector.NAME} search failed: {_failure(exc)}")
                        continue
                    answered += 1
                    found.extend(hits)
        if not answered:
            return None
    else:
        for url in urls:
            try:
                fetch.check_url(url, resolve)
            except Exception:
                continue
            found.append(_web_candidate(url))
    return _first(found, lambda c: c.candidate_id)


def search(run_store, worker: str, order_id: str, token: str, tier: int, *, queries: list[str] | None = None,
           urls: list[str] | None = None, client_factory=fetch.new_client, resolve=socket.getaddrinfo) -> dict:
    """Run tier 2 queries or check tier 3 URLs, cache the candidates under this lease and return them."""
    queries, urls = _strings(queries), _strings(urls)
    if problem := _tier_error(tier):
        return {"error": problem}
    if queries is None or urls is None:
        return {"error": "queries and urls must be lists of strings."}
    if tier == 2 and not queries:
        return {"error": "Send 1 to 3 search queries."}
    queries, urls = queries[:MAX_QUERIES], urls[:MAX_URLS]
    if problem := run_store(lambda s: _lease_error(s, order_id, token, worker)):
        return {"error": problem}

    candidates = _find(tier, queries, urls, client_factory, resolve)
    if candidates is None:
        # A search that reached no database is not a tier 2 attempt, so it can never lead to tier 4.
        return {"error": UNREACHABLE}

    def record(store):
        if problem := _lease_error(store, order_id, token, worker):
            return {"error": problem}
        for c in candidates:
            store.connection.execute(
                "INSERT OR IGNORE INTO procedure_source_candidates "
                "(work_order_id, token, tier, candidate_id, connector, url, title, snippet, licence) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (order_id, token, tier, c.candidate_id, c.connector, c.url, c.title, c.snippet, c.licence))
        store.connection.execute(
            "INSERT OR IGNORE INTO procedure_source_attempts (work_order_id, token, tier) VALUES (?, ?, ?)",
            (order_id, token, tier))
        return {"candidates": [asdict(c) for c in candidates]}
    return run_store(record, write=True)


def _result(store, order_id, attached) -> dict:
    row = store.connection.execute("SELECT stage, source_tier FROM procedure_author_jobs WHERE work_order_id=?",
                                   (order_id,)).fetchone()
    return {"attached": attached, "stage": row["stage"], "source_tier": row["source_tier"]}


def _recorded(store, order_id, token, tier) -> dict | None:
    """The outcome of an earlier submit under this token, once it moved the job on, for a repeated call."""
    row = store.connection.execute(
        "SELECT a.attached FROM procedure_source_attempts a JOIN procedure_author_jobs j "
        "ON j.work_order_id = a.work_order_id WHERE a.work_order_id=? AND a.token=? AND a.tier=? "
        "AND j.source_tier IS NOT NULL", (order_id, token, tier)).fetchone()
    return _result(store, order_id, row["attached"]) if row else None


def _cached(store, order_id, token, tier, picks) -> list | None:
    if not picks:
        return []
    rows = store.connection.execute(
        f"SELECT candidate_id, connector, url, title FROM procedure_source_candidates WHERE work_order_id=? "
        f"AND token=? AND tier=? AND candidate_id IN ({','.join('?' * len(picks))})",
        (order_id, token, tier, *picks)).fetchall()
    by_id = {r["candidate_id"]: dict(r) for r in rows}
    return [by_id[p] for p in picks] if len(by_id) == len(picks) else None


def _download(pick, connectors, client_factory, resolve) -> SourceText:
    with client_factory() as client:  # one client per download, so concurrent fetches share no connection state
        if pick["connector"] == WEB:
            fetched = fetch.fetch_url(client, pick["url"], resolve=resolve)
            text = fetch.extract_text(fetched.content_type, fetched.body)
            source = SourceText(connector=WEB, title=fetch.extract_title(fetched.content_type, fetched.body) or pick["title"],
                                url=pick["url"], licence=None,
                                kind="paper" if fetched.content_type == "application/pdf" else "note", text=text,
                                retrieved_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        else:
            source = connectors[pick["connector"]].fetch(client, pick["candidate_id"])
    library._validate_text(source.text)  # refused here, so the write phase never fails part-way
    return source


def _unavailable(exc: Exception) -> bool:
    """A failure that may clear on a later attempt: a timeout, a dropped connection or an overloaded source."""
    if isinstance(exc, (fetch.FetchUnavailable, httpx.TransportError)):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and fetch.unavailable_status(exc.response.status_code)


def _download_all(picks, client_factory, resolve) -> tuple[list[SourceText], bool]:
    """The downloaded sources, and whether any pick failed in a way that may clear on a later attempt."""
    if not picks:
        return [], False
    connectors = {module.NAME: module for module in method_sources.enabled()}

    def attempt(pick):
        try:
            return _download(pick, connectors, client_factory, resolve), False
        except Exception as exc:
            # A failed download attaches fewer sources; it is not an error.
            _log(f"skipped {pick['connector']} candidate {pick['candidate_id']}: {_failure(exc)}")
            return None, _unavailable(exc)
    with ThreadPoolExecutor(max_workers=MAX_PICKS) as pool:
        results = list(pool.map(attempt, picks))
    sources = [s for s, _ in results if s is not None]
    return _first(sources, lambda s: s.url), any(unavailable for _, unavailable in results)


def submit(run_store, worker: str, order_id: str, token: str, tier: int, picks: list[str], *,
           client_factory=fetch.new_client, resolve=socket.getaddrinfo) -> dict:
    """Download the picked candidates, store and pin them, and let the server decide the tier."""
    if problem := _tier_error(tier):
        return {"error": problem}
    picks = _strings(picks)
    if picks is None:
        return {"error": "picks must be a list of candidate ids."}
    if len(picks) > MAX_PICKS:
        return {"error": f"Pick at most {MAX_PICKS} candidates."}

    def check(store):
        cached = _cached(store, order_id, token, tier, picks)
        if cached is None:
            return {"error": UNKNOWN_PICK}
        if (recorded := _recorded(store, order_id, token, tier)) is not None:
            return recorded
        if problem := _lease_error(store, order_id, token, worker):
            return {"error": problem}
        if store.connection.execute(
                "SELECT 1 FROM procedure_source_attempts WHERE work_order_id=? AND token=? AND tier=?",
                (order_id, token, tier)).fetchone() is None:
            return {"error": "Search this tier with search_method_sources first."}
        return {"picks": cached, "lab_id": WorkOrders(store).get(order_id).lab_id}
    checked = run_store(check)
    if "picks" not in checked:
        return checked

    sources, unavailable = _download_all(checked["picks"], client_factory, resolve)
    if not sources and unavailable:
        # Recording nothing attached would move the order on, possibly to an unsourced draft for good. Fail
        # this attempt instead: the worker reports it and the job is searched again within its attempt limit.
        return {"error": DOWNLOAD_UNAVAILABLE}

    def record(store):
        if (recorded := _recorded(store, order_id, token, tier)) is not None:
            return recorded
        if problem := _lease_error(store, order_id, token, worker):
            return {"error": problem}
        entries = [library.add_fetched(store, worker, lab_id=checked["lab_id"], kind=s.kind, title=s.title,
                                       origin=s.url, connector=s.connector, licence=s.licence,
                                       retrieved_at=s.retrieved_at, text=s.text) for s in sources]
        skipped = {e["document_id"] for e in library.pin(store, order_id, entries)}
        attached = len({e["document_id"] for e in entries} - skipped)
        store.connection.execute(
            "UPDATE procedure_source_attempts SET attached=? WHERE work_order_id=? AND token=? AND tier=?",
            (attached, order_id, token, tier))
        _advance(store, order_id, token)
        return _result(store, order_id, attached)
    return run_store(record, write=True)


def _advance(store, order_id: str, token: str) -> None:
    """Set the source tier from the attempts recorded under this lease, and hand the job to authoring."""
    attempts = {r["tier"]: r["attached"] for r in store.connection.execute(
        "SELECT tier, attached FROM procedure_source_attempts WHERE work_order_id=? AND token=?",
        (order_id, token))}
    found = sorted(tier for tier, attached in attempts.items() if attached > 0)
    if found:
        tier = found[0]
    elif 2 in attempts and (3 in attempts or not web_enabled()):
        tier = 4
    else:
        return
    store.connection.execute(
        "UPDATE procedure_author_jobs SET stage='authoring', source_tier=?, token=NULL, expires=NULL "
        "WHERE work_order_id=?", (tier, order_id))
    store.connection.execute("DELETE FROM procedure_author_failures WHERE work_order_id=?", (order_id,))
    if tier == 4:
        store.connection.execute(
            "UPDATE procedure_decision_evidence SET input_kind='unsourced' WHERE work_order_id=?", (order_id,))
