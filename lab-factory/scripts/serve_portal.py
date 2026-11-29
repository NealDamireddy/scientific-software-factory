"""Serve the combined Lab Factory portal on loopback with a local SQLite store."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import TemporaryDirectory

import uvicorn
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from urllib.parse import urlsplit

from labfactory.hosted import _json_body, make_portal


PROJECT = Path(__file__).resolve().parents[1]
portal = make_portal(PROJECT / "public")
# The header sources in this deployment are exact paths or parenthesized regular expressions.
HEADER_RULES = [
    (re.compile(rule["source"] if "(" in rule["source"] else re.escape(rule["source"])), rule["headers"])
    for rule in json.loads((PROJECT / "vercel.json").read_text())["headers"]
]


async def local_application(scope, receive, send):
    async def send_with_headers(message):
        if message["type"] == "http.response.start":
            headers = MutableHeaders(scope=message)
            for path, fields in HEADER_RULES:
                if path.fullmatch(scope["path"]):
                    for field in fields:
                        headers[field["key"]] = field["value"]
        await send(message)

    if scope["type"] == "http" and scope["path"] == "/api/experiment-review":
        request = Request(scope, receive)
        origin = request.headers.get("origin", "")
        loopback = {"127.0.0.1", "localhost", "::1"}
        try:
            if (request.method != "POST" or os.environ.get("LAB_LOCAL_EXPERIMENT_WORKER") != "1"
                    or request.url.hostname not in loopback or not request.client or request.client.host not in loopback
                    or urlsplit(origin).hostname not in loopback or origin != f"{request.url.scheme}://{request.headers.get('host')}"
                    or request.headers.get("x-forwarded-host", request.headers.get("host")) != request.headers.get("host")
                    or any(ip.strip() not in loopback for ip in request.headers.get("x-forwarded-for", request.client.host).split(","))):
                raise HTTPException(403, "Local experiment review requires an enabled loopback workspace.")
            from lab_codex_worker.experiment_review import DeliveryConflict, review_delivery
            payload = await _json_body(request, 160 * 1024)
            state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
            try:
                body = await run_in_threadpool(review_delivery, payload, state / "lab-factory" / "skill-deliveries")
            except DeliveryConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            except (ValueError, TypeError) as exc:
                raise HTTPException(400, "Check the experiment briefing and skill versions.") from exc
            except (RuntimeError, OSError) as exc:
                raise HTTPException(503, "Local coding worker unavailable. Check its sign-in and retry.") from exc
            response = JSONResponse(body)
        except HTTPException as exc:
            response = JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        response.headers["Cache-Control"] = "private, no-store"
        await response(scope, receive, send_with_headers)
    else:
        await portal(scope, receive, send_with_headers)


def worker_wanted(requested):
    """Start a local worker only when asked to and a signed-in Codex CLI can do the work."""
    if not requested:
        return False
    from labfactory import source_drafter
    if source_drafter.cli_signed_in():
        return True
    print("No Codex CLI found: queued work waits for a worker.", flush=True)
    return False


def report_worker_stopped(task):
    """Say so once if the worker task ends with an error while the server keeps running."""
    if not task.cancelled() and (exc := task.exception()):
        print(f"Local worker stopped: {type(exc).__name__}: {exc}", flush=True)


async def serve_with_worker(port):
    from labfactory import worker
    from labfactory.hosted_auth import token_digest

    identity, token = "Local worker", secrets.token_urlsafe(32)
    configured = json.loads(os.environ.get("LABFACTORY_AGENTS", "{}"))
    os.environ["LABFACTORY_AGENTS"] = json.dumps({**configured, identity: token_digest(token)})
    server = uvicorn.Server(uvicorn.Config(local_application, host="127.0.0.1", port=port, access_log=False))

    async def work():
        while not server.started and not server.should_exit:
            await asyncio.sleep(0.2)
        await worker.run(f"http://127.0.0.1:{port}/mcp", token, identity, stop=lambda: server.should_exit)
    task = asyncio.create_task(work())
    task.add_done_callback(report_worker_stopped)
    try:
        await server.serve()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def serve(database, port, worker=False):
    database.parent.mkdir(parents=True, exist_ok=True)
    for key in ("VERCEL", "VERCEL_ENV"):
        os.environ.pop(key, None)
    os.environ["LABFACTORY_LOCAL_DB"] = str(database)
    os.environ["LABFACTORY_PUBLIC_REVIEW"] = "1"
    os.environ.setdefault("LABFACTORY_AGENTS", "{}")
    print(f"Lab Factory researcher workspace: http://127.0.0.1:{port}/\n"
          f"Local work orders: {database}", flush=True)
    if worker_wanted(worker):
        asyncio.run(serve_with_worker(port))
    else:
        uvicorn.run(local_application, host="127.0.0.1", port=port)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--worker", "--drift-worker", dest="worker", action="store_true",
                        help="Run a local worker for queued drafts, apps, plots and analyses with the signed-in Codex CLI.")
    parser.add_argument("--database", type=Path, default=os.environ.get("LABFACTORY_LOCAL_DB"),
                        help="Use an existing Lab Factory SQLite database.")
    parser.add_argument("--temporary", action="store_true", help="Discard this local session's orders on exit.")
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if not all((PROJECT / f"public/{site}/index.html").is_file() for site in ("evolve", "research")):
        parser.error("Run npm run build:lab from the repository root to build the researcher workspace and EVOLVE demos.")
    if args.temporary:
        with TemporaryDirectory(prefix="lab-portal-") as scratch:
            serve(Path(scratch) / "portal.sqlite3", args.port, args.worker)
    else:
        serve(args.database or PROJECT.parent / "runs/lab-factory/portal.sqlite3", args.port, args.worker)


if __name__ == "__main__":
    main()
