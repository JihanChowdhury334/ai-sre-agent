"""MCP server: lets any MCP client (Claude Desktop, Claude Code, an IDE) look at the shop the way the agent does.

    python -m sre_agent.mcp_server                       # stdio, for a desktop or IDE client
    python -m sre_agent.mcp_server --http --port 8200    # streamable HTTP

Observe and propose only. The tools read health, metrics, logs, deploys and the dependency map, and
propose_remediation records a proposal for a human to approve elsewhere (sre_agent.cli --github-issue or
the incident ticket). Nothing here executes a restart or rollback, and nothing here can read or change the
injected faults: the server never uses the admin token, and there is no chaos tool.
"""
from __future__ import annotations

import argparse
import logging
import time
import uuid

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .config import SERVICES, AgentConfig, load_dotenv
from .tools import PENDING, Incident, Toolbox, Trace

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
# Proposing changes nothing in the shop; it only adds an entry to the proposal list.
PROPOSE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


def build_server(cfg: AgentConfig | None = None, metrics=None) -> MCPServer:
    """metrics: tests pass a fake; otherwise each call reads live metrics (Prometheus or a scrape)."""
    cfg = cfg or AgentConfig()
    proposals: list[dict] = []
    mcp = MCPServer(
        name="ai-sre-agent",
        instructions=("Read-only view of the shop (users, orders, payments on Postgres) plus a way to propose a "
                      "fix. Start with list_services, check metrics for every service, then logs and deploys. "
                      "propose_remediation only records a proposal; a human approves and runs it."),
    )

    def toolbox(since_minutes: float) -> Toolbox:
        incident = Incident(id=f"mcp-{uuid.uuid4().hex[:8]}", alert="(MCP session)",
                            window_start=time.time() - max(1.0, since_minutes) * 60)
        trace = Trace(incident, agent="mcp")
        return Toolbox(cfg, incident, trace, approver=lambda _proposal: PENDING, metrics=metrics)

    @mcp.tool(annotations=READ)
    def list_services() -> dict:
        """Every component with its health check result, running version and dependencies. Start here."""
        return toolbox(10).call("list_services", {})

    @mcp.tool(annotations=READ)
    def get_service_metrics(service: str) -> dict:
        """Golden signals for one service (users, orders or payments): request rate, 5xx rate, p50/p95 latency,
        CPU cores, memory and its growth, DB pool use, and calls to its dependencies. Takes a few seconds:
        memory growth is measured over a short window."""
        return toolbox(10).call("get_service_metrics", {"service": service})

    @mcp.tool(annotations=READ)
    def get_error_logs(service: str, since_minutes: float = 10) -> dict:
        """WARNING and worse log lines for one service, grouped with counts, from the last since_minutes."""
        return toolbox(since_minutes).call("get_error_logs", {"service": service})

    @mcp.tool(annotations=READ)
    def get_recent_deploys(service: str | None = None, since_minutes: float = 10) -> dict:
        """Deploys in the last since_minutes, per service (omit service for all)."""
        args = {"service": service} if service else {}
        return toolbox(since_minutes).call("get_recent_deploys", args)

    @mcp.tool(annotations=READ)
    def get_dependency_graph() -> dict:
        """Which services call which. Errors in a caller can come from a failing dependency."""
        return toolbox(10).call("get_dependency_graph", {})

    @mcp.tool(annotations=PROPOSE)
    def propose_remediation(service: str, action: str, reason: str) -> dict:
        """Propose restart, rollback or escalate for one service, with the evidence in reason. This does NOT
        run anything: the proposal waits for a human to approve and apply it."""
        if service not in SERVICES and service != "postgres":
            return {"error": f"service must be one of {SERVICES + ['postgres']}"}
        result = toolbox(10).call("propose_remediation", {"service": service, "action": action, "reason": reason})
        if "error" not in result:
            result = {**result, "id": len(proposals) + 1, "status": "pending_approval",
                      "detail": "Recorded for a human to approve. Nothing was changed."}
            proposals.append(result)
        return result

    @mcp.tool(annotations=READ)
    def list_proposals() -> dict:
        """Fixes proposed in this server session, all waiting for human approval."""
        return {"proposals": list(proposals)}

    return mcp


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--port", type=int, default=8200)
    args = ap.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per metrics scrape is noise in a client's log
    server = build_server()
    if args.http:
        server.run("streamable-http", port=args.port)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
