"""One long-running worker: draft procedures, build analysis apps and plots, and author tabular analyses over MCP."""

import argparse
import asyncio
import os
from pathlib import Path
import sys
import time

from . import source_drafter, tabular_worker
from .context import experiment_from_dict, lab_from_dict

MAX_FAILURES = 3
CHECK_IN_EVERY = 60
RETRY_DELAYS = (2, 10)
READY_CHECK_EVERY = 60
NOT_READY_WAIT = 30
PAUSE_AFTER = 3
PAUSE = 600


def _now():
    return time.monotonic()


def _log(message):
    print(f"Worker: {message}", file=sys.stderr, flush=True)


async def _deliver(session, reconnect, name, args):
    """Call a tool; a transport error is retried on fresh sessions after each of RETRY_DELAYS, a refusal never is."""
    try:
        return await tabular_worker._call(session, name, args)
    except tabular_worker.Refused:
        raise
    except Exception as exc:
        failure = exc
    for delay in RETRY_DELAYS if reconnect else ():
        _log(f"{name} did not get through ({type(failure).__name__}); retrying in {delay} seconds")
        await asyncio.sleep(delay)
        try:
            async with reconnect() as fresh:
                return await tabular_worker._call(fresh, name, args)
        except tabular_worker.Refused:
            raise
        except Exception as exc:
            failure = exc
    raise failure


async def _report_failure(session, reconnect, worker, order_id, token, error):
    try:
        await _deliver(session, reconnect, "fail_procedure_draft", {
            "worker": worker, "work_order_id": order_id, "token": token, "error": error})
    except Exception as exc:
        _log(f"could not report the failure of {order_id}: {type(exc).__name__}: {exc}")


async def draft_step(session, worker, reconnect=None):
    """Claim one queued draft, author it and submit it; return "idle" (no job), "submitted" or "failed".

    A failure is reported to the server, never raised. A finished draft is delivered on fresh sessions from
    `reconnect` (a callable returning an async context manager) if the connection dropped meanwhile.
    """
    job = (await tabular_worker._call(session, "claim_procedure_draft", {"worker": worker}))["job"]
    if job is None:
        return "idle"
    order_id, token = job["work_order_id"], job["token"]
    _log(f"drafting {order_id}")
    try:
        lab = lab_from_dict(job["lab"])
        experiment = experiment_from_dict(job["experiment"], allow_unassigned=True)
        outcome = await asyncio.to_thread(source_drafter.author, lab, experiment, job["context"])
    except Exception as exc:
        error = str(exc) or type(exc).__name__
        _log(f"{order_id} failed: {error}")
        await _report_failure(session, reconnect, worker, order_id, token, error)
        return "failed"
    try:
        result = await _deliver(session, reconnect, "submit_procedure_draft", {
            "worker": worker, "work_order_id": order_id, "token": token, "outcome": outcome})
        _log(f"submitted {order_id} ({result['state']})")
        return "submitted"
    except tabular_worker.Refused as exc:
        # A refused submit counts as a failed attempt, exactly like an authoring error.
        error = str(exc).removeprefix("submit_procedure_draft: ")
        _log(f"{order_id} failed: {error}")
        await _report_failure(session, reconnect, worker, order_id, token, error)
    except Exception as exc:
        # If the submit was committed the token is stale and this changes nothing; if the server keeps erroring
        # it counts the attempt; if the site is unreachable the report fails too and the lease simply expires.
        _log(f"could not deliver the draft of {order_id}: {type(exc).__name__}: {exc}")
        await _report_failure(session, reconnect, worker, order_id, token,
                              f"The draft could not be delivered: {type(exc).__name__}")
    return "failed"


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


class _Gate:
    """What the loop knows about itself: whether it can draft, and whether drafting is paused."""

    def __init__(self):
        self.ready = None
        self.checked_at = None
        self.failed_in_a_row = 0
        self.paused_until = 0.0

    @property
    def paused(self):
        return _now() < self.paused_until

    @property
    def connected(self):
        return bool(self.ready) and not self.paused


async def _check_in(url, token, worker, gate):
    """Tell the site every CHECK_IN_EVERY seconds that this worker is connected, whatever it is busy with.

    A worker that cannot draft, or has paused drafting, stays silent, so the site does not queue work for it.
    """
    while True:
        await asyncio.sleep(CHECK_IN_EVERY)
        if not gate.connected:
            continue
        try:
            async with tabular_worker.connect(url, token) as session:
                await tabular_worker._call(session, "worker_check_in", {"worker": worker})
        except Exception as exc:
            _log(f"check-in failed: {type(exc).__name__}: {exc}")


async def _signed_in(gate, ready):
    """The answer of `ready`, asked in a thread at most every READY_CHECK_EVERY seconds; transitions are logged."""
    if gate.checked_at is None or _now() - gate.checked_at >= READY_CHECK_EVERY:
        answer = bool(await asyncio.to_thread(ready))
        gate.checked_at = _now()
        if not answer and gate.ready is not False:
            _log("Codex CLI is not signed in; not claiming work.")
        elif answer and gate.ready is False:
            _log("Codex CLI is signed in; claiming work.")
        gate.ready = answer
    return gate.ready


def _count(gate, outcome):
    """Pause drafting after PAUSE_AFTER failed drafts in a row; a submitted draft starts the count again."""
    if outcome == "submitted":
        gate.failed_in_a_row = 0
    elif outcome == "failed":
        gate.failed_in_a_row += 1
        if gate.failed_in_a_row >= PAUSE_AFTER:
            gate.paused_until = _now() + PAUSE
            _log(f"{PAUSE_AFTER} drafts failed in a row; not claiming drafts for {PAUSE // 60} minutes.")


async def _logged(step, coroutine, default=False):
    try:
        return await coroutine
    except Exception as exc:
        _log(f"{step} failed: {type(exc).__name__}: {exc}")
        return default


async def run(url, token, worker, *, interval=5.0, once=False, stop=lambda: False, ready=None):
    ready = ready or source_drafter.cli_signed_in
    failures, gate = {}, _Gate()
    checking = None if once else asyncio.create_task(_check_in(url, token, worker, gate))
    try:
        while not stop():
            if not await _signed_in(gate, ready):
                if once:
                    return
                await asyncio.sleep(max(interval, NOT_READY_WAIT))
                continue
            busy = False
            try:
                async with tabular_worker.connect(url, token) as session:
                    if not gate.paused:
                        outcome = await _logged("Drafting", draft_step(
                            session, worker, lambda: tabular_worker.connect(url, token)), "idle")
                        _count(gate, outcome)
                        busy = outcome != "idle"
                    busy = await _logged("Analysis", analysis_step(session, worker, failures)) or busy
            except Exception as exc:
                _log(f"{type(exc).__name__}: {exc}")
            if once:
                return
            if not busy:
                await asyncio.sleep(interval)
    finally:
        if checking:
            checking.cancel()
            await asyncio.gather(checking, return_exceptions=True)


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
