"""One long-running worker: draft procedures, build analysis apps and plots, and author tabular analyses over MCP."""

import argparse
import asyncio
import os
from pathlib import Path
import sys

from . import source_drafter, tabular_worker
from .context import experiment_from_dict, lab_from_dict

MAX_FAILURES = 3


def _log(message):
    print(f"Worker: {message}", file=sys.stderr, flush=True)


async def draft_step(session, worker):
    """Claim one queued draft, author it and submit it; a failure is reported to the server, never raised."""
    job = (await tabular_worker._call(session, "claim_procedure_draft", {"worker": worker}))["job"]
    if job is None:
        return False
    order_id, token = job["work_order_id"], job["token"]
    _log(f"drafting {order_id}")
    try:
        lab = lab_from_dict(job["lab"])
        experiment = experiment_from_dict(job["experiment"], allow_unassigned=True)
        outcome = await asyncio.to_thread(source_drafter.author, lab, experiment, job["context"])
        result = await tabular_worker._call(session, "submit_procedure_draft", {
            "worker": worker, "work_order_id": order_id, "token": token, "outcome": outcome})
        _log(f"submitted {order_id} ({result['state']})")
    except Exception as exc:
        # A refused submit counts as a failed attempt, exactly like an authoring error.
        error = str(exc).removeprefix("submit_procedure_draft: ") or type(exc).__name__
        _log(f"{order_id} failed: {error}")
        await tabular_worker._call(session, "fail_procedure_draft", {
            "worker": worker, "work_order_id": order_id, "token": token, "error": error})
    return True


async def analysis_step(session, worker, failures):
    """Process the first order that has work and has not failed three times; True when one was processed."""
    for order_id in await tabular_worker.candidates(session, worker):
        if failures.get(order_id, 0) >= MAX_FAILURES:
            continue
        try:
            if await tabular_worker.process(session, order_id, worker):
                _log(f"processed {order_id}")
                return True
        except Exception as exc:
            failures[order_id] = failures.get(order_id, 0) + 1
            _log(f"{order_id} failed ({failures[order_id]} of {MAX_FAILURES}): {type(exc).__name__}: {exc}")
            return False
    return False


async def run(url, token, worker, *, interval=5.0, once=False, stop=lambda: False):
    failures = {}
    while not stop():
        busy = False
        try:
            async with tabular_worker.connect(url, token) as session:
                busy = await draft_step(session, worker)
                busy = await analysis_step(session, worker, failures) or busy
        except Exception as exc:
            _log(f"{type(exc).__name__}: {exc}")
        if once:
            return
        if not busy:
            await asyncio.sleep(interval)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="labfactory worker", description=__doc__)
    parser.add_argument("--url", required=True, help="The site's MCP endpoint, such as https://lab.example/mcp")
    parser.add_argument("--worker", required=True, help="Name assigned to the MCP bearer token")
    parser.add_argument("--token-file", type=Path, help="Private file containing the worker's MCP token")
    parser.add_argument("--interval", type=float, default=5.0, help="Seconds to wait when there is no work")
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit")
    args = parser.parse_args(argv)
    try:
        token = args.token_file.read_text().strip() if args.token_file else os.environ.get("LAB_FACTORY_AGENT_TOKEN")
    except OSError as exc:
        parser.error(f"Cannot read the token file: {exc.strerror}.")
    if not token:
        parser.error("Provide --token-file or LAB_FACTORY_AGENT_TOKEN.")
    try:
        tabular_worker._endpoint(args.url)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        asyncio.run(run(args.url, token, args.worker, interval=args.interval, once=args.once))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
