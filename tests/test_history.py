"""The lookup of similar past incidents: no services, no network, no API key."""
import json
import sys
from pathlib import Path

import pytest

from sre_agent.agent import run_llm_agent
from sre_agent.config import AgentConfig
from sre_agent.history import HISTORY_FILE, History, findings
from sre_agent.llm import ScriptedProvider
from sre_agent.tools import Incident, Toolbox, Trace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from build_history import build  # noqa: E402
from run_eval import load_scenarios  # noqa: E402

HEALTHY = {"error_rate_5xx": 0.0, "latency_p95_ms": 20, "cpu_cores_used": 0.04, "memory_rss_mb": 70,
           "memory_growth_mb_per_min": 0.0, "db_pool": {"in_use": 1, "max": 5, "waiting": 0}, "downstream_calls": {}}
LEAK = {**HEALTHY, "latency_p95_ms": 2100, "db_pool": {"in_use": 5, "max": 5, "waiting": 12}}


def step(tool, service, result):
    return {"tool": tool, "args": {"service": service}, "result": result}


def test_findings_describe_the_incident_and_stop_at_the_first_fix():
    logs = {"groups": [{"msg": "request failed", "example": {"error": "PoolTimeout: no connection after 2 s"}}]}
    got = findings([step("get_service_metrics", "users", HEALTHY), step("get_service_metrics", "orders", LEAK),
                    step("get_error_logs", "orders", logs),
                    step("propose_remediation", "orders", {}),
                    step("get_service_metrics", "orders", HEALTHY)])
    assert got == ["orders: db pool full", "orders: log request failed (PoolTimeout)", "orders: slow", "users: healthy"]


def test_a_rare_finding_beats_common_ones():
    h = History([{"id": "common", "findings": ["orders: slow", "users: healthy"]},
                 {"id": "common2", "findings": ["orders: slow", "payments: healthy"]},
                 {"id": "leak", "findings": ["users: db pool full"]}])
    best = h.similar(["orders: slow", "orders: db pool full"])[0]
    assert best["id"] == "leak"  # another service, same rare finding
    assert h.similar(["orders: never seen before"]) == []


def test_history_holds_dev_incidents_only_and_does_not_name_them():
    names = {s["id"] for s in load_scenarios(None)}
    text = HISTORY_FILE.read_text()
    assert not [n for n in names if f'"{n}"' in text]
    assert len(json.loads(text)["incidents"]) == len(load_scenarios(None, "dev"))
    with pytest.raises(SystemExit, match="not dev scenarios"):
        build({"results": [{"scenario": load_scenarios(None, "test")[0]["id"]}]}, {"some-dev-scenario"})


class Metrics:
    def summary(self, service):
        return LEAK if service == "orders" else HEALTHY


def test_tool_is_offered_only_when_switched_on(tmp_path):
    inc = Incident("i", "orders: slow", 0.0)
    seen = {}

    class Spy(ScriptedProvider):
        def conversation(self, system, tools):
            seen["tools"], seen["system"] = [t["name"] for t in tools], system
            return super().conversation(system, tools)

    done = [("submit_diagnosis", {"root_cause_service": "none", "fault_type": "none"})]
    for on in (False, True):
        cfg = AgentConfig(log_dir=str(tmp_path), evidence_gate=False, past_incidents=on)
        run_llm_agent(Spy([done]), inc, cfg, metrics=Metrics())
        assert ("find_similar_incidents" in seen["tools"]) is on
        assert ("find_similar_incidents" in seen["system"]) is on


def test_lookup_needs_readings_first_then_finds_the_same_fault(tmp_path):
    inc = Incident("i", "orders: slow", 0.0)
    tb = Toolbox(AgentConfig(log_dir=str(tmp_path), past_incidents=True), inc, Trace(inc, "t"), metrics=Metrics())
    assert "read the metrics" in tb.call("find_similar_incidents", {})["error"]
    for s in ("users", "orders", "payments"):
        tb.call("get_service_metrics", {"service": s})
    best = tb.call("find_similar_incidents", {})["similar_incidents"][0]
    assert best["causes"][0]["fault_type"] == "db_connection_leak"
