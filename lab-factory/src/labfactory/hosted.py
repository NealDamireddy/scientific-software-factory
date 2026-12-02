"""ASGI entry point for the reviewer API and authenticated remote agents."""

from dataclasses import asdict
from functools import partial
import base64
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote, urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import analysis_context, analysis_requests, first_draft, investigations, research_experiments, procedure_demo, procedure_drafts, source_drafter, sourcing, workers
from . import b12_service, briefing, experiment_catalog, honey_service, library, reference_orders, references, tabular_service
from .artifacts import render_artifact
from .context import ContextError, experiment_from_dict, lab_from_dict, unique_fields
from .hosted_auth import Access, PUBLIC_REVIEWER, SESSION_COOKIE, SESSION_SECONDS
from .hosted_mcp import make_mcp_app
from .hosted_storage import HostedStorageError, run_store
from .memory import NotSteward
from .store import NotFound
from .workorders import WorkOrderError, WorkOrders

EXAMPLES = Path(__file__).with_name("examples")
if not EXAMPLES.is_dir():
    # The wheel includes these two source-controlled examples inside the package.
    EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
BODY_LIMIT = 1024 * 1024
HISTORY_PAGE = 30
STREAM_CHUNK = 64 * 1024


def _access() -> Access:
    try:
        return Access.from_env()
    except (KeyError, ValueError):
        raise HTTPException(503, "Sign-in is unavailable. Check the deployment configuration.") from None


def _response(data, status=200):
    headers = {"Cache-Control": "private, no-store"}
    response = JSONResponse(data, status_code=status, headers=headers)
    if len(response.body) <= BODY_LIMIT:
        return response

    # Large individual records and older API clients can still produce >4.5 MB.
    # Vercel supports streamed Python responses without a fixed Content-Length.
    async def chunks():
        body = memoryview(response.body)
        for start in range(0, len(body), STREAM_CHUNK):
            yield body[start:start + STREAM_CHUNK]
    return StreamingResponse(chunks(), status_code=status, media_type="application/json", headers=headers)


async def _json_body(request: Request, limit=BODY_LIMIT) -> dict:
    scheme = "https" if os.getenv("VERCEL") else request.url.scheme
    origin = request.headers.get("origin")
    trusted = {f"{scheme}://{request.headers.get('host')}", request.scope.get("research_origin")}
    dev_origin = os.getenv("LABFACTORY_DEV_UI_ORIGIN")
    if dev_origin and not os.getenv("VERCEL") and urlsplit(dev_origin).hostname in ("127.0.0.1", "localhost", "::1"):
        trusted.add(dev_origin)
    if not origin or origin not in trusted:
        raise HTTPException(403, "Supply the same origin as the reviewer API.")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Send application/json.")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > limit:
            raise HTTPException(413, "The JSON record exceeds the request size limit.")
        body.extend(part)
    try:
        data = json.loads(body, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(400, f"Invalid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object.")
    return data


def _reviewer(request: Request) -> str:
    who = _access().reviewer(request.cookies.get(SESSION_COOKIE))
    if not who:
        raise HTTPException(401, "Sign in to the lab.")
    return who


def _session_data(access, name):
    data = {"reviewer": name}
    if access.public_review:
        data["access_mode"] = "public"
    if name:
        data["agent_names"] = sorted(access.agents)
    return data


async def session(request):
    access = _access()
    return _response(_session_data(access, access.reviewer(request.cookies.get(SESSION_COOKIE))))


async def login(request):
    data = await _json_body(request)
    access = _access()
    if access.public_review:
        return _response(_session_data(access, PUBLIC_REVIEWER))
    name = data.get("name")
    if not await run_in_threadpool(access.verify_password, name, data.get("password")):
        raise HTTPException(401, "Incorrect reviewer name or password.")
    res = _response(_session_data(access, name))
    res.set_cookie(SESSION_COOKIE, access.session(name), max_age=SESSION_SECONDS,
                   secure=True, httponly=True, samesite="strict", path="/")
    return res


async def logout(request):
    await _json_body(request)
    if _access().public_review:
        res = _response({"error": "Public reviewer access is always active."}, 409)
    else:
        res = _response({"reviewer": None})
    res.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="strict", path="/")
    return res


def _history_page(store, id, before=None):
    rows = list(store.connection.execute(
        """SELECT rowid AS cursor, event, actor, at, submission, note FROM events
           WHERE work_order_id=? AND rowid<=? ORDER BY rowid DESC LIMIT ?""",
        (id, before - 1 if before is not None else 2**63 - 1, HISTORY_PAGE + 1),
    ))
    visible = rows[:HISTORY_PAGE]
    next_cursor = visible[-1]["cursor"] if len(rows) > HISTORY_PAGE else None
    history = []
    for row in reversed(visible):
        event = dict(row)
        event.pop("cursor")
        history.append(event)
    return history, next_cursor


def _details(store, id, submission=None, before_event=None):
    orders = WorkOrders(store)
    page = {}
    with store.read_transaction():
        order = orders.get(id)
        claim_id = orders.active_claim_id(order)
        claimed_at = None
        if claim_id is not None:
            claimed_at = store.connection.execute(
                """SELECT strftime('%Y-%m-%dT%H:%M:%SZ', at) FROM events
                   WHERE work_order_id=? AND event='claimed' ORDER BY rowid DESC LIMIT 1""",
                (id,),
            ).fetchone()[0]
        brief = store.reference_brief(id)
        if order.kind == "procedure" and (draft := procedure_drafts.info(store, id)):
            page["draft"] = {**draft, "automatic": bool(store.connection.execute(
                "SELECT 1 FROM automatic_procedures WHERE work_order_id=?", (id,)).fetchone())}
            if not page["draft"]["automatic"] and not draft["demo"]:
                sources = brief or (briefing.load(store, id) or {}).get("reference_library") or {}
                page["draft"]["suggested_sources"] = [
                    {key: source[key] for key in ("id", "title", "locator")} for source in sources.get("findings", [])
                ]
            lab, experiment = orders.pinned_context(id)
        reports = {}
        if tabular_service.is_order(order) and before_event is None:
            page["analysis"] = {**tabular_service.reviewer_context(store, order),
                                "project_id": investigations.app_project(store, order.id)}
            page["runs"] = tabular_service.list_runs(store.connection, id)
            reports = {r["submission"]: json.loads(r["report"]) for r in store.connection.execute(
                "SELECT submission,report FROM tabular_reports WHERE work_order_id=?", (id,))}
        if honey_service.is_honey_order(order) and before_event is None and submission in (None, "latest"):
            page["runs"] = honey_service.list_runs(store.connection, id)
        if before_event is not None:
            submissions = []
            history, page["before_event"] = _history_page(store, id, before_event)
        elif submission is not None:
            sub = orders.submission(id, None if submission == "latest" else submission)
            submissions = [sub] if sub else []
            history, page["before_event"] = _history_page(store, id) if submission == "latest" else ([], None)
            page["older_submission"] = sub.number - 1 if sub and sub.number > 1 else None
        else:
            submissions = orders.submissions(id)
            history = orders.history(id)
    values = []
    for sub in submissions:
        rendered = render_artifact(order.kind, sub.artifact, experiment_id=order.experiment_id)
        value = {**asdict(sub), "rendered": rendered}
        if "draft" in page:
            value["source_passages"] = procedure_drafts.review_passages(lab, experiment, sub.artifact)
        if tabular_service.is_order(order):
            value["control"] = reports.get(sub.number)
        values.append(value)
    if brief is not None:
        page["reference_brief"] = brief
    return {
        "order": {**asdict(order), "claim_id": claim_id, "claimed_at": claimed_at},
        "submissions": values, "history": history, **page,
    }


def _positive_integer(value):
    try:
        parsed = int(value)
        if 0 < parsed < 2**63:
            return parsed
    except ValueError:
        pass
    raise HTTPException(400, "Expected a positive integer for the page cursor.")


async def order_detail(request):
    _reviewer(request)
    id = request.path_params["id"]
    submission = request.query_params.get("submission")
    before_event = request.query_params.get("before_event")
    if submission is not None and before_event is not None:
        raise HTTPException(400, "Request submissions or earlier history separately.")
    if submission is not None and submission != "latest":
        submission = _positive_integer(submission)
    if before_event is not None:
        before_event = _positive_integer(before_event)
    return _response(await run_in_threadpool(run_store, lambda store: _details(store, id, submission, before_event)))


async def order_list(request):
    reviewer = _reviewer(request)
    if request.method == "GET":
        orders = await run_in_threadpool(run_store, lambda store: [asdict(o) for o in WorkOrders(store).list()])
        return _response({"orders": orders})
    data = await _json_body(request)
    if not isinstance(data.get("experiment_id"), str):
        raise HTTPException(400, "Provide an experiment ID.")
    pins = ("expected_experiment_revision", "expected_lab_revision")
    check_revisions = any(key in data for key in pins)
    if check_revisions and not all(type(data.get(key)) is int and data[key] > 0 for key in pins):
        raise HTTPException(400, "Supply both expected revisions as positive integers.")

    def create(store):
        with store.transaction():
            order = WorkOrders(store).create(
                data["experiment_id"], data.get("kind"), data.get("objective"), actor=reviewer,
            )
            if check_revisions and (order.experiment_revision, order.lab_revision) != (data[pins[0]], data[pins[1]]):
                raise WorkOrderError("The experiment or lab has changed. Refresh the experiment before creating an order.")
            return order

    order = await run_in_threadpool(run_store, create, write=True)
    return _response({"id": order.id}, 201)


async def context_put(request):
    _reviewer(request)
    data = await _json_body(request)
    kind = request.path_params["kind"]
    if kind == "lab":
        record = lab_from_dict(data)
        def save(store):
            return store.put_lab(record)
    elif kind == "experiment":
        record = experiment_from_dict(data)
        def save(store):
            return store.put_experiment(record)
    else:
        raise HTTPException(404, "Unknown context kind.")
    revision = await run_in_threadpool(run_store, save, write=True)
    return _response({"id": record.id, "revision": revision.number, "digest": revision.digest})


async def experiment_list(request):
    _reviewer(request)
    return _response(await run_in_threadpool(run_store, experiment_catalog.list_experiments))


async def experiment_detail(request):
    _reviewer(request)
    experiment_id = request.path_params["id"]
    detail = await run_in_threadpool(run_store, lambda store: experiment_catalog.experiment_detail(store, experiment_id))
    return _response(detail)


async def order_context(request):
    _reviewer(request)
    order_id = request.path_params["id"]
    context = await run_in_threadpool(run_store, lambda store: experiment_catalog.order_context(store, order_id))
    return _response(context)


async def example(request):
    reviewer = _reviewer(request)
    await _json_body(request)
    lab = lab_from_dict(json.loads((EXAMPLES / "uvvis-lab.json").read_text(encoding="utf-8")))
    exp = experiment_from_dict(json.loads((EXAMPLES / "b12-experiment.json").read_text(encoding="utf-8")))

    def create(store):
        # Seed absent records only. Preserve any revisions saved by this lab.
        try:
            store.get_lab(lab.id)
        except NotFound:
            store.put_lab(lab)
        try:
            store.get_experiment(exp.id)
        except NotFound:
            store.put_experiment(exp)
        return WorkOrders(store).create(exp.id, "run_plan", "Read the reference solution at 550 nm", actor=reviewer)
    order = await run_in_threadpool(run_store, create, write=True)
    return _response({"id": order.id}, 201)


async def b12_catalog(request):
    _reviewer(request)
    return _response(await run_in_threadpool(run_store, b12_service.catalog))


async def analysis_catalog(request):
    _reviewer(request)
    catalog = await run_in_threadpool(run_store, tabular_service.catalog)
    return _response({**catalog, "language_profiles": {
        name: {"verifier": profile.verifier, "instructions": profile.instructions}
        for name, profile in tabular_service.LANGUAGE_PROFILES.items()}})


async def analysis_create(request):
    person = _reviewer(request)
    data = await _json_body(request)
    result = await run_in_threadpool(run_store, lambda s: tabular_service.create_order(s, person, data), write=True)
    return _response(result, 201)


async def analysis_request(request, *, prefix):
    actor = _reviewer(request)
    key = request.path_params.get("id")
    if key and not key.startswith(prefix):
        raise NotFound("Unknown analysis request.")
    if request.method == "POST":
        data = await _json_body(request)
        def write(store):
            return analysis_requests.answer(store, key, actor, data) if key else analysis_requests.create(store, actor, data, prefix)
        return _response(await run_in_threadpool(run_store, write, write=True), 200 if key else 201)
    if key and request.url.path.endswith("/app"):
        html = await run_in_threadpool(run_store, lambda store: analysis_requests.download(store, key))
        return Response(html, media_type="application/octet-stream", headers={"Cache-Control": "private, no-store",
                        "X-Content-Type-Options": "nosniff", "Content-Disposition": 'attachment; filename="analysis-app.html"'})
    return _response(await run_in_threadpool(run_store, lambda store: {**analysis_requests.detail(store, key), "project_id": investigations.app_project(store, key)}
                                             if key else {"requests": analysis_requests.listing(store, prefix=prefix)}))


offline_requests = partial(analysis_request, prefix=analysis_requests.APP_PREFIX)
stage_requests = partial(analysis_request, prefix=analysis_requests.PLOT_PREFIX)


async def analysis_order(request):
    _reviewer(request)
    id = request.path_params["id"]

    def detail(store):
        if not tabular_service.is_order(WorkOrders(store).get(id)):
            raise NotFound("No general analysis order with that ID")
        return _details(store, id)

    return _response(await run_in_threadpool(run_store, detail))


async def analysis_upload(request):
    _reviewer(request)
    params = request.path_params
    if "run_id" in params:
        run_id = _positive_integer(params["run_id"])
        name, content = await run_in_threadpool(run_store, lambda s: tabular_service.run_original(s, params["id"], run_id))
    else:
        name, content = await run_in_threadpool(run_store, lambda s: tabular_service.original(s, params["id"], params["kind"]))
    return Response(content.encode("utf-8"), media_type="application/octet-stream", headers={
        "Cache-Control": "private, no-store",
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
    })


async def analysis_action(request):
    person = _reviewer(request)
    data = await _json_body(request)
    id = request.path_params["id"]
    operation = tabular_service.run if request.url.path.endswith("/runs") else tabular_service.replace_control
    result = await run_in_threadpool(run_store, lambda s: operation(s, id, person, data), write=True)
    return _response(result, 201)


async def research_projects(request):
    _reviewer(request)
    if request.method == "POST":
        data = await _json_body(request)
        if "app_id" in data:
            return _response(await run_in_threadpool(run_store, lambda s: investigations.attach_app(
                s, data.get("project_id"), data["app_id"]), write=True))
        if "project_id" in data:
            return _response(await run_in_threadpool(run_store, lambda s: research_experiments.set_hypothesis(
                s, data["project_id"], data.get("hypothesis")), write=True))
        return _response(await run_in_threadpool(run_store, lambda s: investigations.register(
            s, data.get("title"), data.get("lab_id"), data.get("hypothesis")), write=True))
    if field := request.query_params.get("resources"):
        return _response(await run_in_threadpool(run_store, lambda s: investigations.library(s, field)))
    project = request.query_params.get("project")
    operation = (lambda s: investigations.inventory(s, project)) if project else investigations.projects
    return _response(await run_in_threadpool(run_store, operation))


async def edit_experiment(request):
    actor = _reviewer(request)
    data = await _json_body(request)
    experiment = request.path_params.get("id")
    def save(store):
        if experiment is not None:
            return research_experiments.update(store, experiment, data)
        return research_experiments.create(store, actor, data)
    return _response(await run_in_threadpool(run_store, save, write=True))


async def investigate(request):
    actor = _reviewer(request)
    data = await _json_body(request)
    return _response(await run_in_threadpool(run_store, lambda s: investigations.resolve(s, actor, data), write=True))


async def procedures(request):
    reviewer = _reviewer(request)
    if request.method == "GET":
        return _response(await run_in_threadpool(run_store, procedure_drafts.catalog))
    data = await _json_body(request)

    def create(store):
        if set(data) == {"demo"} and data["demo"] is True:
            return procedure_demo.start(store, reviewer)
        if set(data) != {"experiment_id"} or not isinstance(data["experiment_id"], str):
            raise HTTPException(400, "Choose a saved experiment.")
        return procedure_drafts.create(store, data["experiment_id"], reviewer).id

    return _response({"id": await run_in_threadpool(run_store, create, write=True)}, 201)


async def procedure_source(request):
    reviewer = _reviewer(request)
    data = await _json_body(request)
    def save(store):
        if store.connection.execute("SELECT 1 FROM automatic_procedures WHERE work_order_id=?", (request.path_params["id"],)).fetchone():
            raise WorkOrderError("Answer this automatic draft through its procedure detail.")
        return procedure_drafts.add_source(store, request.path_params["id"], reviewer,
                                           data.get("title"), data.get("text"), data.get("source_id"))
    return _response({"id": await run_in_threadpool(run_store, save, write=True)}, 201)


async def automatic_procedure(request):
    reviewer = _reviewer(request)
    order_id = request.path_params.get("id")
    if request.method == "GET":
        if order_id is None:
            return _response(await run_in_threadpool(run_store, first_draft.catalog))
        return _response(await run_in_threadpool(run_store, lambda store: first_draft.detail(store, order_id)))
    data = await _json_body(request)

    def write(store):
        if order_id is None:
            return first_draft.start(store, reviewer, data)
        return first_draft.answer(store, reviewer, order_id, data)

    result = await run_in_threadpool(run_store, write, write=True)
    # Queued work (finding sources, then drafting) is accepted, not yet created.
    return _response(result, 202 if result["state"] in ("drafting", "finding_sources") else 201)


async def procedure_draft_source(request):
    reviewer = _reviewer(request)
    data = await _json_body(request)
    order_id = request.path_params["id"]
    result = await run_in_threadpool(
        run_store, lambda store: first_draft.attach_source(store, reviewer, order_id, data), write=True)
    return _response(result, 202 if result["state"] in ("drafting", "finding_sources") else 201)


async def procedure_retry(request):
    _reviewer(request)
    if await _json_body(request):
        raise HTTPException(400, "Retry a draft with an empty JSON object.")
    order_id = request.path_params["id"]

    def retry(store):
        author = source_drafter.job_state(store, order_id)
        if author is None:
            raise NotFound("This draft has no author job.")
        if author["state"] != "failed":
            raise WorkOrderError("This draft has not failed.")
        source_drafter.retry(store, order_id)
        return first_draft.detail(store, order_id)

    return _response(await run_in_threadpool(run_store, retry, write=True))


async def connected_workers(request):
    _reviewer(request)

    def read(store):
        return {"workers": workers.active(store), "connected": workers.any_active(store)}

    return _response(await run_in_threadpool(run_store, read))


async def method_sources(request):
    _reviewer(request)
    return _response({"enabled": sourcing.enabled(), "web": sourcing.web_enabled(),
                      "connectors": sourcing.connector_labels()})


async def honey_catalog(request):
    _reviewer(request)
    return _response(await run_in_threadpool(run_store, honey_service.catalog))


async def honey_create(request):
    reviewer = _reviewer(request)
    if await _json_body(request):
        raise HTTPException(400, "Start the honey analysis with an empty JSON object.")
    data = await run_in_threadpool(run_store, lambda s: honey_service.create_order(s, reviewer), write=True)
    return _response(data, 201)


async def honey_order(request):
    _reviewer(request)
    order_id = request.path_params["id"]

    def detail(store):
        honey_service.require_order(WorkOrders(store).get(order_id))
        return _details(store, order_id)

    return _response(await run_in_threadpool(run_store, detail))


async def honey_run(request):
    reviewer = _reviewer(request)
    data = await _json_body(request)
    if set(data) not in ({"readings"}, {"readings", "submission"}) or (
        "submission" in data and type(data["submission"]) is not int
    ):
        raise HTTPException(400, "Supply duplicate simulated refractive-index readings and optionally the submission number.")
    order_id = request.path_params["id"]
    result = await run_in_threadpool(
        run_store, lambda s: honey_service.run(s, order_id, reviewer, data["readings"], data.get("submission")),
        write=True,
    )
    return _response(result, 201)


async def analysis_experiments(request):
    _reviewer(request)
    return _response(await run_in_threadpool(run_store, analysis_context.choices))


async def reference_catalog(request):
    _reviewer(request)
    return _response(await run_in_threadpool(references.catalog))


async def reference_search(request):
    _reviewer(request)
    instrument = request.query_params.get("instrument", "all")
    objective = request.query_params.get("q", "")
    result = await run_in_threadpool(references.search, instrument, objective)
    ids = [finding["id"] for finding in result["findings"]]
    try:
        shared = await run_in_threadpool(run_store, lambda store: library.visible(store, None, ids)) if ids else {}
    except (HostedStorageError, sqlite3.DatabaseError):
        shared = {}  # The text badge is optional: the search itself must still work.
    if shared:
        result = {**result, "findings": [{**f, "library_text": True} if f["id"] in shared else f
                                         for f in result["findings"]]}
    return _response(result)


def _entry_id(request):
    value = request.path_params["entry_id"]
    if not value.isascii() or not value.isdigit() or int(value) < 1:
        raise NotFound("Library entry not found")
    return int(value)


async def library_entries(request):
    reviewer = _reviewer(request)
    if request.method == "GET":
        lab_id = request.query_params.get("lab_id")
        return _response({"entries": await run_in_threadpool(run_store, lambda store: library.latest(store, lab_id))})
    data = await _json_body(request)
    text, extra = data.get("text"), set(data) - {"text", "source_id", "title", "lab_id"}
    if extra or not isinstance(text, str) or any(
            key in data and not isinstance(data[key], str) for key in ("source_id", "title", "lab_id")):
        raise ContextError("Send text and optionally a source_id, title and lab_id, all as text.")
    entry = await run_in_threadpool(run_store, lambda store: library.add(
        store, reviewer, text, source_id=data.get("source_id"), title=data.get("title"),
        lab_id=data.get("lab_id")), write=True)
    return _response(entry, 201)


async def library_entry(request):
    _reviewer(request)
    entry_id = _entry_id(request)
    return _response(await run_in_threadpool(run_store, lambda store: library.get(store, entry_id)))


async def library_share(request):
    reviewer = _reviewer(request)
    entry_id = _entry_id(request)
    data = await _json_body(request)
    if set(data) != {"lab_id"} or not isinstance(data["lab_id"], str):
        raise ContextError("Choose an entry from this lab.")
    return _response(await run_in_threadpool(
        run_store, lambda store: library.share(store, reviewer, entry_id, data["lab_id"]), write=True))


async def reference_order(request):
    reviewer = _reviewer(request)
    data = await _json_body(request)
    created = await run_in_threadpool(
        run_store, lambda store: reference_orders.create_order(store, reviewer, data, draft=request.url.path == "/api/procedures/references"), write=True,
    )
    return _response(created, 201)


async def b12_order(request):
    reviewer = _reviewer(request)
    options = await _json_body(request)
    if set(options) - {"mode"} or options.get("mode", "example") not in ("agent", "example"):
        raise HTTPException(400, "Choose example or agent mode.")

    def create(store):
        data = b12_service.create_order(store, reviewer)
        if options.get("mode") != "agent":
            # Replay the versioned agent-written example as a new candidate for this lab.
            source = Path(__file__).with_name("b12_example.py").read_text(encoding="utf-8")
            orders = WorkOrders(store)
            worker = "Codex (bundled example)"
            orders.claim(data["id"], worker)
            submitted = orders.submit(data["id"], worker, {"source": source})
            if not submitted.passed:
                raise WorkOrderError("The example source failed verification against the pinned experiment.")
        return data

    data = await run_in_threadpool(run_store, create, write=True)
    return _response(data, 201)


async def b12_readings(request):
    reviewer = _reviewer(request)
    id = request.path_params["id"]
    if request.method == "GET":
        return _response(await run_in_threadpool(run_store, lambda store: b12_service.list_readings(store, id)))
    data = await _json_body(request)
    if set(data) != {"readings"}:
        raise HTTPException(400, "Supply three simulated absorbance readings.")
    try:
        values = await run_in_threadpool(
            run_store, lambda store: b12_service.save_readings(store, id, reviewer, data["readings"]), write=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return _response(values, 201)


async def b12_run(request):
    reviewer = _reviewer(request)
    id = request.path_params["id"]
    reading_id = _positive_integer(request.path_params["reading_id"])
    data = await _json_body(request)
    if set(data) != {"submission"} or type(data["submission"]) is not int or not 0 < data["submission"] < 2**63:
        raise HTTPException(400, "Supply the approved submission number.")
    result = await run_in_threadpool(
        run_store, lambda store: b12_service.run_readings(store, id, reading_id, reviewer, data["submission"]),
        write=True,
    )
    return _response(result)


async def decide(request):
    person = _reviewer(request)
    data = await _json_body(request)
    if data.pop("expected_reviewer", person) != person:
        raise HTTPException(409, "Reviewer changed in another tab. Reload the page and review the submission again.")
    id = request.path_params["id"]
    action = request.path_params["action"]
    if action == "requeue":
        claim_id = data.get("claim_id")
        if type(claim_id) is not int or claim_id < 1:
            raise HTTPException(400, "Provide a positive claim ID.")
        if set(data) != {"claim_id", "reason"}:
            raise HTTPException(400, "Provide the claim ID and reason.")
        order = await run_in_threadpool(
            run_store, lambda store: WorkOrders(store).requeue(id, person, claim_id, data["reason"]),
            write=True,
        )
        return _response({"id": order.id, "status": order.status})
    number = data.get("submission")
    if type(number) is not int or number < 1:
        raise HTTPException(400, "Provide a positive submission number.")
    if action == "approve" and set(data) in ({"submission"}, {"submission", "signoffs"}):
        def review(store):
            return WorkOrders(store).approve(id, person, number, data.get("signoffs"))
    elif action == "reject" and set(data) == {"submission", "reason"}:
        def review(store):
            return WorkOrders(store).reject(id, person, number, data["reason"])
    else:
        raise HTTPException(400, "Invalid review decision or fields.")
    order = await run_in_threadpool(run_store, review, write=True)
    return _response({"id": order.id, "status": order.status})


_MEMORY_ENTRIES = {
    "notes": ({"text"}, {"note_type", "about"}),
    "conventions": ({"text"}, set()),
    "maintenance": ({"instrument_id", "text"}, {"event", "occurred_at"}),
    "calibrations": ({"instrument_id", "calibration"}, set()),
    "stewards": ({"person"}, set()),
    "imports": ({"filename", "content_base64"}, {"vendor", "instrument_id"}),
}
_MEMORY_ACTIONS = {"promote": (set(), {"note"}), "dismiss": ({"reason"}, set()), "retire": ({"reason"}, set())}


def _memory_body(data, required, optional):
    if not required <= set(data) or set(data) - required - optional:
        raise HTTPException(400, f"Supply {', '.join(sorted(required))}"
                            + (f" and optionally {', '.join(sorted(optional))}." if optional else "."))
    from .memory import require_finite
    require_finite(data)
    return data


async def memory_lab(request):
    lab_id = request.path_params["lab_id"]
    _reviewer(request)
    from . import memory_read
    read = memory_read.queue if request.url.path.endswith("/queue") else memory_read.overview
    return _response(await run_in_threadpool(run_store, lambda store: read(store, lab_id)))


async def memory_entry(request):
    actor = _reviewer(request)
    lab_id, entry = request.path_params["lab_id"], request.path_params["entry"]
    if entry not in _MEMORY_ENTRIES:
        raise HTTPException(404, "Unknown memory entry.")
    d = _memory_body(await _json_body(request, 6 * 1024 * 1024 if entry == "imports" else BODY_LIMIT),
                     *_MEMORY_ENTRIES[entry])
    from . import memory

    def add(store):
        if entry == "notes":
            return memory.add_note(store, lab_id, actor, d["text"], d.get("note_type", "general"), d.get("about", []))
        if entry == "conventions":
            return memory.add_convention(store, lab_id, actor, d["text"])
        if entry == "maintenance":
            return memory.add_maintenance(store, lab_id, d["instrument_id"], actor, d["text"],
                                          d.get("event", "maintenance"), d.get("occurred_at"))
        if entry == "calibrations":
            return memory.add_calibration(store, lab_id, d["instrument_id"], actor, d["calibration"])
        if entry == "imports":
            from . import memory_import
            try:
                content = base64.b64decode(d["content_base64"], validate=True)
            except (TypeError, ValueError):
                raise ContextError("content_base64 must be base64 text") from None
            return memory_import.import_file(store, lab_id, actor, d["filename"], content,
                                             d.get("vendor"), d.get("instrument_id"))
        return memory.add_steward(store, lab_id, d["person"], actor)

    return _response(await run_in_threadpool(run_store, add, write=True), 201)


async def memory_node(request):
    _reviewer(request)
    depth = request.query_params.get("depth", "1")
    if not re.fullmatch(r"[0-9]{1,3}", depth):
        raise HTTPException(400, "depth must be a whole number from 1 to 3.")
    from . import memory_read
    return _response(await run_in_threadpool(
        run_store, lambda store: memory_read.node_detail(store, request.path_params["id"], int(depth))))


async def memory_review(request):
    actor = _reviewer(request)
    id, action = request.path_params["id"], request.path_params["action"]
    if action not in _MEMORY_ACTIONS:
        raise HTTPException(404, "Unknown memory action.")
    d = _memory_body(await _json_body(request), *_MEMORY_ACTIONS[action])
    from . import memory
    if action == "promote":
        def review(store):
            return memory.promote(store, id, actor, d.get("note", ""))
    else:
        def review(store):
            return getattr(memory, action)(store, id, actor, d["reason"])
    return _response(await run_in_threadpool(run_store, review, write=True))


async def memory_reuse_decision(request):
    actor = _reviewer(request)
    d = _memory_body(await _json_body(request), {"resource_id", "project_id", "decision", "note"}, set())
    from . import memory_reuse
    return _response(await run_in_threadpool(
        run_store, lambda store: memory_reuse.decide_reuse(
            store, d["resource_id"], d["project_id"], actor, d["decision"], d["note"]), write=True), 201)


async def domain_error(request, exc):
    if isinstance(exc, HTTPException):
        return _response({"error": exc.detail}, exc.status_code)
    if isinstance(exc, HostedStorageError):
        return _response({"error": "Lab storage is unavailable. Refresh the order before retrying."}, 503)
    status = 404 if isinstance(exc, NotFound) else 403 if isinstance(exc, NotSteward) else 409 if isinstance(exc, WorkOrderError) else 400
    return _response({"error": str(exc)}, status)


reviewer_api = Starlette(routes=[
    Route("/api/session", session), Route("/api/login", login, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]), Route("/api/orders", order_list, methods=["GET", "POST"]),
    Route("/api/orders/{id}", order_detail), Route("/api/orders/{id}/context", order_context),
    Route("/api/orders/{id}/{action}", decide, methods=["POST"]),
    Route("/api/research-projects", research_projects, methods=["GET", "POST"]),
    Route("/api/research-experiments", edit_experiment, methods=["POST"]),
    Route("/api/research-experiments/{id}", edit_experiment, methods=["POST"]),
    Route("/api/investigations", investigate, methods=["POST"]),
    Route("/api/experiments", experiment_list), Route("/api/experiments/{id:path}", experiment_detail),
    Route("/api/context/{kind}", context_put, methods=["POST"]), Route("/api/example", example, methods=["POST"]),
    Route("/api/references", reference_catalog), Route("/api/references/search", reference_search),
    Route("/api/references/orders", reference_order, methods=["POST"]),
    Route("/api/library", library_entries, methods=["GET", "POST"]),
    Route("/api/library/{entry_id}", library_entry), Route("/api/library/{entry_id}/share", library_share, methods=["POST"]),
    Route("/api/analysis", analysis_catalog), Route("/api/analysis/orders", analysis_create, methods=["POST"]),
    Route("/api/analysis/drift", stage_requests, methods=["GET", "POST"]),
    Route("/api/analysis/drift/{id}", stage_requests),
    Route("/api/analysis/drift/{id}/answers", stage_requests, methods=["POST"]),
    Route("/api/analysis/drift/{id}/app", stage_requests),
    Route("/api/analysis/apps", offline_requests, methods=["GET", "POST"]),
    Route("/api/analysis/apps/{id}", offline_requests),
    Route("/api/analysis/apps/{id}/answers", offline_requests, methods=["POST"]),
    Route("/api/analysis/apps/{id}/app", offline_requests),
    Route("/api/analysis/orders/{id}", analysis_order),
    Route("/api/analysis/orders/{id}/uploads/{kind}", analysis_upload),
    Route("/api/analysis/orders/{id}/runs/{run_id}/readings", analysis_upload),
    Route("/api/analysis/orders/{id}/runs", analysis_action, methods=["POST"]),
    Route("/api/analysis/orders/{id}/control", analysis_action, methods=["POST"]),
    Route("/api/analysis/experiments", analysis_experiments),
    Route("/api/procedures", procedures, methods=["GET", "POST"]),
    Route("/api/procedures/references", reference_order, methods=["POST"]),
    Route("/api/procedures/{id}/source", procedure_source, methods=["POST"]),
    Route("/api/procedure-drafts", automatic_procedure, methods=["GET", "POST"]),
    Route("/api/procedure-drafts/{id}", automatic_procedure, methods=["GET"]),
    Route("/api/procedure-drafts/{id}/answers", automatic_procedure, methods=["POST"]),
    Route("/api/procedure-drafts/{id}/sources", procedure_draft_source, methods=["POST"]),
    Route("/api/procedure-drafts/{id}/retry", procedure_retry, methods=["POST"]),
    Route("/api/workers", connected_workers, methods=["GET"]),
    Route("/api/method-sources", method_sources, methods=["GET"]),
    Route("/api/honey", honey_catalog), Route("/api/honey/orders", honey_create, methods=["POST"]),
    Route("/api/honey/orders/{id}", honey_order),
    Route("/api/honey/orders/{id}/run", honey_run, methods=["POST"]),
    Route("/api/b12", b12_catalog), Route("/api/b12/orders", b12_order, methods=["POST"]),
    Route("/api/b12/orders/{id}/readings", b12_readings, methods=["GET", "POST"]),
    Route("/api/b12/orders/{id}/readings/{reading_id}/run", b12_run, methods=["POST"]),
    Route("/api/memory/labs/{lab_id}", memory_lab), Route("/api/memory/labs/{lab_id}/queue", memory_lab),
    Route("/api/memory/labs/{lab_id}/{entry}", memory_entry, methods=["POST"]),
    Route("/api/memory/nodes/{id}", memory_node), Route("/api/memory/nodes/{id}/{action}", memory_review, methods=["POST"]),
    Route("/api/memory/reuse", memory_reuse_decision, methods=["POST"]),
], exception_handlers={cls: domain_error for cls in (HTTPException, ContextError, NotFound, NotSteward, WorkOrderError, HostedStorageError)})

def research_access(api, origin):
    if not origin:
        return api
    parsed = urlsplit(origin)
    local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if (not parsed.hostname or parsed.username or parsed.password or "*" in origin
            or parsed.scheme not in (("https", "http") if local else ("https",))
            or origin != f"{parsed.scheme}://{parsed.netloc}"):
        raise ValueError("LABFACTORY_RESEARCH_ORIGIN must be an exact HTTPS origin or a loopback HTTP origin.")
    cors = CORSMiddleware(api, allow_origins=[origin], allow_credentials=True,
                          allow_methods=["GET", "POST"], allow_headers=["Content-Type"])

    async def routed(scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (path in ("/api/experiments", "/api/research-projects", "/api/investigations", "/api/workers", "/api/method-sources") or any(
            path == base or path.startswith(base + "/") for base in ("/api/analysis/apps", "/api/procedure-drafts", "/api/research-experiments", "/api/library")
        )):
            await cors({**scope, "research_origin": origin}, receive, send)
        else:
            await api(scope, receive, send)

    return routed


research_api = research_access(reviewer_api, os.getenv("LABFACTORY_RESEARCH_ORIGIN"))
mcp = make_mcp_app(run_store, lambda headers: _access().authenticate_agent(headers))


async def application(scope, receive, send):
    if scope["type"] == "http" and scope["path"] in ("/mcp", "/mcp/"):
        await mcp(scope, receive, send)
    else:
        await research_api(scope, receive, send)


def make_portal(public_directory: Path):
    """Serve the researcher workspace and its static assets on the same origin as the API and MCP."""
    static = Starlette(
        routes=[Mount("/", app=StaticFiles(directory=public_directory, html=True))],
        exception_handlers={HTTPException: domain_error},
    )

    async def portal(scope, receive, send):
        if scope["type"] != "http" or scope["path"].split("/", 2)[1] in {"api", "mcp"}:
            await application(scope, receive, send)
        elif scope["path"] == "/" and (public_directory / "research/index.html").is_file():
            await static({**scope, "path": "/research/index.html"}, receive, send)
        elif scope["path"] == "/index.html" and (public_directory / "research/index.html").is_file():
            await RedirectResponse("/")(scope, receive, send)
        elif scope["path"] == "/examples/measurement-record.csv":
            await static({**scope, "path": "/research/examples/measurement-record.csv"}, receive, send)
        else:
            await static(scope, receive, send)

    return portal
