"""Expose the agent interface over MCP on a local SQLite database."""

from mcp.server.fastmcp import FastMCP
from pydantic import StrictInt

from . import reference_resources
from .agent import AgentTools
from .store import Store


def build_server(db_path: str) -> FastMCP:
    server = FastMCP("Lab Factory")

    @server.tool()
    def list_work_orders(status: str = "open") -> list[dict] | dict:
        """List work orders with the given status."""
        with Store(db_path) as store:
            return AgentTools(store).list_work_orders(status)

    @server.tool()
    def get_work_order_context(work_order_id: str, query: str = "", offset: int = 0) -> dict:
        """Read pinned context, artifact format, and feedback from the previous reviewer."""
        with Store(db_path) as store:
            return AgentTools(store).get_work_order_context(work_order_id, query, offset)

    @server.tool()
    def claim_work_order(work_order_id: str, worker: str, untagged_artifact: dict | None = None) -> dict:
        """Claim an open order and return its claim ID. Include untagged_artifact to preflight an untagged upload."""
        with Store(db_path) as store:
            return AgentTools(store).claim_work_order(work_order_id, worker, untagged_artifact=untagged_artifact)

    @server.tool()
    def submit_artifact(work_order_id: str, worker: str, artifact: dict, claim_id: StrictInt | None = None) -> dict:
        """Submit with the claim ID captured before starting work. Reuse the ID on retries."""
        with Store(db_path) as store:
            return AgentTools(store).submit_artifact(work_order_id, worker, artifact, claim_id)

    @server.tool()
    def get_lab_memory(lab_id: str, node_id: str = "", kind: str = "") -> dict:
        """Read what this lab has learned: instruments, calibrations, protocols, runs and notes. Items marked verified: false have not been checked by a lab steward."""
        with Store(db_path) as store:
            return AgentTools(store).get_lab_memory(lab_id, node_id, kind)

    reference_resources.register(server)
    return server
