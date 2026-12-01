"""Expose the agent interface over MCP on a local SQLite database."""

from mcp.server.fastmcp import FastMCP
from pydantic import StrictInt

from . import reference_resources, sourcing
from .agent import AgentTools
from .store import Store


def build_server(db_path: str) -> FastMCP:
    server = FastMCP("Lab Factory")

    # Source finding runs several short transactions with network calls between them; each opens the database.
    def run_store(operation, *, write=False):
        with Store(db_path) as store:
            with store.transaction() if write else store.read_transaction():
                return operation(store)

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
    def claim_procedure_draft(worker: str) -> dict:
        """Lease the oldest queued procedure draft, or return no job."""
        with Store(db_path) as store:
            return AgentTools(store).claim_procedure_draft(worker)

    @server.tool()
    def worker_check_in(worker: str) -> dict:
        """Record that you are connected, without claiming anything. Call it while you work on a long task."""
        with Store(db_path) as store:
            return AgentTools(store).worker_check_in(worker)

    @server.tool()
    def submit_procedure_draft(worker: str, work_order_id: str, token: str, outcome: dict) -> dict:
        """Submit the authored outcome for a leased draft; the host verifies it before recording it."""
        with Store(db_path) as store:
            return AgentTools(store).submit_procedure_draft(worker, work_order_id, token, outcome)

    @server.tool()
    def fail_procedure_draft(worker: str, work_order_id: str, token: str, error: str) -> dict:
        """Release a leased draft and count one failed attempt."""
        with Store(db_path) as store:
            return AgentTools(store).fail_procedure_draft(worker, work_order_id, token, error)

    @server.tool()
    def search_method_sources(worker: str, work_order_id: str, token: str, tier: int,
                              queries: list[str] = [], urls: list[str] = []) -> dict:
        """Search method databases (tier 2, 1 to 3 queries) or check web pages (tier 3, up to 3 https URLs) for a draft that is finding sources."""
        return sourcing.search(run_store, worker, work_order_id, token, tier, queries=queries, urls=urls)

    @server.tool()
    def submit_procedure_sources(worker: str, work_order_id: str, token: str, tier: int, picks: list[str]) -> dict:
        """Attach up to 3 candidates found by search_method_sources at this tier; an empty list records that none fit."""
        return sourcing.submit(run_store, worker, work_order_id, token, tier, picks)

    @server.tool()
    def get_lab_memory(lab_id: str, node_id: str = "", kind: str = "") -> dict:
        """Read what this lab has learned: instruments, calibrations, protocols, runs and notes. Items marked verified: false have not been checked by a lab steward."""
        with Store(db_path) as store:
            return AgentTools(store).get_lab_memory(lab_id, node_id, kind)

    reference_resources.register(server)
    return server
