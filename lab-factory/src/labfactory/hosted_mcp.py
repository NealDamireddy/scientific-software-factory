"""Authenticated, stateless Streamable HTTP transport for the agent operations."""

import json
import logging
import os
from urllib.parse import urlsplit

from anyio import to_thread
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import StrictInt
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route, Router
from starlette.types import ASGIApp, Receive, Scope, Send

from . import reference_resources, sourcing
from .agent import AgentTools


logger = logging.getLogger(__name__)


def _transport_security() -> TransportSecuritySettings:
    origins = {
        f"https://{os.environ[key]}"
        for key in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL")
        if os.environ.get(key)
    }
    if custom := os.environ.get("LABFACTORY_PUBLIC_ORIGIN"):
        origins.add(custom.rstrip("/"))
    hosts = {urlsplit(origin).netloc for origin in origins}
    if not os.environ.get("VERCEL"):
        for host in ("localhost", "127.0.0.1", "[::1]"):
            hosts.update((host, host + ":*"))
            origins.update(("http://" + host, "http://" + host + ":*"))
    return TransportSecuritySettings(allowed_hosts=sorted(hosts), allowed_origins=sorted(origins))


def _artifact_limit_error(artifact):
    try:
        encoded = json.dumps(artifact, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return "artifact must contain valid UTF-8 JSON"
    if len(encoded) > 128 * 1024:
        return "hosted artifacts can contain at most 128 KiB of compact UTF-8 JSON"
    steps = artifact.get("steps")
    if isinstance(steps, list) and len(steps) > 256:
        return "hosted artifacts can contain at most 256 steps"

    # Instrument and command names appear on several check results per step.
    def check_action(action):
        for key in ("instrument_id", "command"):
            if isinstance(action.get(key), str) and len(action[key]) > 256:
                return f"{key} can contain at most 256 characters"
        if isinstance(action.get("settings"), list) and len(action["settings"]) > 256:
            return "each hosted action can contain at most 256 settings"
        return None

    if error := check_action(artifact):
        return error
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict):
                action = step.get("action", step)
                if isinstance(action, dict) and (error := check_action(action)):
                    return error
    return None


def _agent_server(run_store, agent_name: str, security: TransportSecuritySettings) -> FastMCP:
    server = FastMCP(
        "Lab Factory", stateless_http=True, json_response=True, transport_security=security,
    )

    async def stored(operation, *, write=False):
        try:
            return await to_thread.run_sync(
                lambda: run_store(lambda store: operation(AgentTools(store)), write=write)
            )
        except Exception as exc:
            # Database/provider errors can contain connection details. Keep them off the wire.
            logger.error("Agent store operation failed (%s)", type(exc).__name__)
            if write:
                raise RuntimeError(
                    "The write could not be confirmed. Read the work order with "
                    "get_work_order_context and check its status. If still in progress, ask a reviewer "
                    "to check the latest numbered submission before retrying."
                ) from None
            raise RuntimeError("The lab store is unavailable. Retry the read.") from None

    @server.tool()
    async def list_work_orders(status: str = "open") -> list[dict] | dict:
        """List work orders with the given status."""
        return await stored(lambda agent: agent.list_work_orders(status))

    @server.tool()
    async def get_work_order_context(work_order_id: str, query: str = "", offset: int = 0) -> dict:
        """Read pinned context, artifact format, and feedback from the previous reviewer."""
        return await stored(lambda agent: agent.get_work_order_context(work_order_id, query, offset))

    @server.tool()
    async def claim_work_order(work_order_id: str, worker: str, untagged_artifact: dict | None = None) -> dict:
        """Claim an open order under your authenticated name and return its claim ID.

        For a prebuilt untagged upload, provide untagged_artifact to check eligibility before claiming.
        """
        if worker != agent_name:
            return {"error": "worker must match the authenticated agent name"}
        if untagged_artifact is not None and (error := _artifact_limit_error(untagged_artifact)):
            return {"error": error}
        return await stored(
            lambda agent: agent.claim_work_order(work_order_id, worker, untagged_artifact=untagged_artifact),
            write=True,
        )

    @server.tool()
    async def submit_artifact(work_order_id: str, worker: str, artifact: dict, claim_id: StrictInt | None = None) -> dict:
        """Submit with the claim ID captured before starting work. Reuse the ID on retries."""
        if worker != agent_name:
            return {"error": "worker must match the authenticated agent name"}
        if error := _artifact_limit_error(artifact):
            return {"error": error}
        return await stored(lambda agent: agent.submit_artifact(work_order_id, worker, artifact, claim_id), write=True)

    def draft_denied(worker):
        return {"error": "worker must match the authenticated agent name"} if worker != agent_name else None

    @server.tool()
    async def claim_procedure_draft(worker: str) -> dict:
        """Lease the oldest queued procedure draft under your authenticated name, or return no job."""
        return draft_denied(worker) or await stored(lambda agent: agent.claim_procedure_draft(worker), write=True)

    @server.tool()
    async def worker_check_in(worker: str) -> dict:
        """Record that you are connected, without claiming anything. Call it while you work on a long task."""
        return draft_denied(worker) or await stored(lambda agent: agent.worker_check_in(worker), write=True)

    @server.tool()
    async def submit_procedure_draft(worker: str, work_order_id: str, token: str, outcome: dict) -> dict:
        """Submit the authored outcome for a leased draft; the host verifies it before recording it."""
        if denied := draft_denied(worker):
            return denied
        try:
            size = len(json.dumps(outcome, allow_nan=False).encode())
        except (ValueError, RecursionError):
            return {"error": "outcome must contain valid JSON"}
        if size > 512 * 1024:
            return {"error": "outcome can contain at most 512 KiB of JSON"}
        if isinstance(outcome.get("candidate"), dict) and (error := _artifact_limit_error(outcome["candidate"])):
            return {"error": error}
        return await stored(lambda agent: agent.submit_procedure_draft(worker, work_order_id, token, outcome),
                            write=True)

    @server.tool()
    async def fail_procedure_draft(worker: str, work_order_id: str, token: str, error: str) -> dict:
        """Release a leased draft and count one failed attempt."""
        return draft_denied(worker) or await stored(
            lambda agent: agent.fail_procedure_draft(worker, work_order_id, token, error), write=True)

    async def sourced(operation):
        """Run a source-finding call on the server's own store; it opens several transactions itself."""
        if not sourcing.enabled():
            return {"error": "Source finding is available in local workspaces."}
        try:
            return await to_thread.run_sync(lambda: operation(run_store))
        except Exception as exc:
            # Database/provider errors can contain connection details. Keep them off the wire.
            logger.error("Source finding operation failed (%s)", type(exc).__name__)
            raise RuntimeError("Source finding could not be completed. Retry the call.") from None

    @server.tool()
    async def search_method_sources(worker: str, work_order_id: str, token: str, tier: int,
                                    queries: list[str] = [], urls: list[str] = []) -> dict:
        """Search method databases (tier 2, 1 to 3 queries) or check web pages (tier 3, up to 3 https URLs) for a draft that is finding sources."""
        return draft_denied(worker) or await sourced(lambda run: sourcing.search(
            run, worker, work_order_id, token, tier, queries=queries, urls=urls))

    @server.tool()
    async def submit_procedure_sources(worker: str, work_order_id: str, token: str, tier: int,
                                       picks: list[str]) -> dict:
        """Attach up to 3 candidates found by search_method_sources at this tier; an empty list records that none fit."""
        return draft_denied(worker) or await sourced(lambda run: sourcing.submit(
            run, worker, work_order_id, token, tier, picks))

    @server.tool()
    async def get_lab_memory(lab_id: str, node_id: str = "", kind: str = "") -> dict:
        """Read what this lab has learned: instruments, calibrations, protocols, runs and notes. Items marked verified: false have not been checked by a lab steward."""
        return await stored(lambda agent: agent.get_lab_memory(lab_id, node_id, kind))

    reference_resources.register(server)
    return server


def make_mcp_app(run_store, authenticate_agent) -> ASGIApp:
    """Serve POST /mcp with a credential-bound identity and a request-local MCP lifespan."""
    security = _transport_security()

    class AgentEndpoint:
        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            headers = Headers(scope=scope)
            credentials = headers.getlist("authorization")
            name = None
            if len(credentials) == 1:
                scheme, _, token = credentials[0].partition(" ")
                if scheme.lower() == "bearer" and token.strip():
                    try:
                        name = authenticate_agent(headers)
                    except HTTPException as exc:
                        if exc.status_code != 503:
                            raise
                        unavailable = JSONResponse(
                            {"error": "Agent authentication is unavailable."},
                            status_code=503, headers={"Cache-Control": "no-store"},
                        )
                        await unavailable(scope, receive, send)
                        return
            if not name:
                denied = JSONResponse(
                    {"error": "A valid agent bearer token is required."}, status_code=401,
                    headers={"WWW-Authenticate": 'Bearer realm="Lab Factory"', "Cache-Control": "no-store"},
                )
                await denied(scope, receive, send)
                return
            # A Vercel invocation may have no ASGI startup/shutdown events. Start and
            # close this request's own manager, even during concurrent warm invocations.
            server = _agent_server(run_store, name, security)
            server.streamable_http_app()
            async with server.session_manager.run():
                await server.session_manager.handle_request(scope, receive, send)

    endpoint = AgentEndpoint()
    return Router(routes=[Route(path, endpoint, methods=["POST"]) for path in ("/mcp", "/mcp/")])
