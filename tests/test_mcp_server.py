"""The MCP server exposes observe and propose tools only, and a proposal never changes anything."""
import asyncio
import json

import pytest

pytest.importorskip("mcp")
from sre_agent import mcp_server, telemetry, tools  # noqa: E402
from sre_agent.config import AgentConfig  # noqa: E402


class FakeMetrics:
    def summary(self, service):
        return {"service": service, "latency_p95_ms": 4850, "db_pool": {"in_use": 5, "max": 5}}


def call(server, name, args=None):
    result = asyncio.run(server.call_tool(name, args or {}))
    assert not result.is_error, result
    return json.loads(result.content[0].text)


@pytest.fixture
def server(monkeypatch, tmp_path):
    def never(*_args, **_kwargs):
        raise AssertionError("the MCP server must never execute a remediation")

    monkeypatch.setattr(tools, "execute_remediation", never)
    monkeypatch.setattr(telemetry, "health", lambda cfg, s: {"status": "up", "version": "v1.4.2"})
    return mcp_server.build_server(AgentConfig(log_dir=str(tmp_path)), metrics=FakeMetrics())


def test_only_observe_and_propose_tools(server):
    listed = asyncio.run(server.list_tools())
    names = {t.name for t in listed}
    assert names == {"list_services", "get_service_metrics", "get_error_logs", "get_recent_deploys",
                     "get_dependency_graph", "propose_remediation", "list_proposals"}
    assert not any(word in n for n in names for word in ("chaos", "admin", "execute", "approve", "restart"))
    read_only = {t.name for t in listed if t.annotations and t.annotations.read_only_hint}
    assert read_only == names - {"propose_remediation"}


def test_observe_tools_return_the_agent_view(server):
    assert call(server, "get_service_metrics", {"service": "orders"})["latency_p95_ms"] == 4850
    services = call(server, "list_services")
    assert services["orders"]["depends_on"] == ["users", "payments", "postgres"]
    assert "postgres" in services


def test_a_proposal_is_recorded_and_nothing_runs(server):
    out = call(server, "propose_remediation", {"service": "orders", "action": "restart", "reason": "pool 5/5"})
    assert out["status"] == "pending_approval" and out["approved"] is None and out["id"] == 1
    assert "result" not in out  # execute_remediation was never reached (the fixture would have failed)
    assert [p["service"] for p in call(server, "list_proposals")["proposals"]] == ["orders"]


def test_bad_proposals_are_refused(server):
    assert "error" in call(server, "propose_remediation", {"service": "orders", "action": "delete", "reason": "x"})
    assert "error" in call(server, "propose_remediation", {"service": "billing", "action": "restart", "reason": "x"})
    assert call(server, "list_proposals") == {"proposals": []}


def test_server_has_no_admin_access():
    import inspect
    source = inspect.getsource(mcp_server)
    assert "admin_token" not in source and "/admin/chaos" not in source and "ADMIN_TOKEN" not in source
