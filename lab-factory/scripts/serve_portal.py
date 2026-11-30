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
from starlette.datastructures import MutableHeaders

from labfactory.hosted import application


PROJECT = Path(__file__).resolve().parents[1]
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

    await application(scope, receive, send_with_headers)


async def serve_with_worker(database, port):
    from labfactory.hosted_auth import token_digest
    from labfactory.store import Store
    from labfactory.tabular_worker import once

    identity, token = "Local drift author", secrets.token_urlsafe(32)
    os.environ["LABFACTORY_AGENTS"] = json.dumps({identity: token_digest(token)})
    server = uvicorn.Server(uvicorn.Config(local_application, host="127.0.0.1", port=port, access_log=False))

    async def work():
        with Store(database) as store:
            while not server.should_exit:
                if server.started:
                    jobs = store.connection.execute(
                        "SELECT id FROM drift_requests WHERE status='open' OR (status='in_progress' AND worker=?) "
                        "ORDER BY rowid", (identity,)).fetchall()
                    for job in jobs:
                        if server.should_exit:
                            break
                        try:
                            await once(f"http://127.0.0.1:{port}/mcp", token, identity, job["id"])
                        except Exception as exc:
                            print(f"Local drift author: {type(exc).__name__}: {exc}", flush=True)
                await asyncio.sleep(3)
    task = asyncio.create_task(work())
    try:
        await server.serve()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def serve(database, port, drift_worker=False):
    database.parent.mkdir(parents=True, exist_ok=True)
    for key in ("VERCEL", "VERCEL_ENV"):
        os.environ.pop(key, None)
    os.environ["LABFACTORY_LOCAL_DB"] = str(database)
    os.environ["LABFACTORY_PUBLIC_REVIEW"] = "1"
    os.environ.setdefault("LABFACTORY_AGENTS", "{}")
    print(f"Lab Factory local reviewer and EVOLVE demos: http://127.0.0.1:{port}/\n"
          f"Local work orders: {database}", flush=True)
    if drift_worker:
        asyncio.run(serve_with_worker(database, port))
    else:
        uvicorn.run(local_application, host="127.0.0.1", port=port)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--drift-worker", action="store_true", help="Process local drift requests with the signed-in Codex CLI.")
    parser.add_argument("--temporary", action="store_true", help="Discard this local session's orders on exit.")
    args = parser.parse_args()
    if not args.drift_worker and not (PROJECT / "public/evolve/index.html").is_file():
        parser.error("Run npm run build:lab from the repository root to build the EVOLVE demos.")
    if args.temporary:
        with TemporaryDirectory(prefix="lab-portal-") as scratch:
            serve(Path(scratch) / "portal.sqlite3", args.port, args.drift_worker)
    else:
        serve(PROJECT.parent / "runs/lab-factory/portal.sqlite3", args.port, args.drift_worker)


if __name__ == "__main__":
    main()
