"""Agent unit tests: no services, no network, no API key."""
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sre_agent import telemetry
from sre_agent.agent import run_llm_agent
from sre_agent.config import AgentConfig
from sre_agent.llm import ScriptedProvider, _AnthropicConversation, _OpenAIConversation, ToolCall
from sre_agent.tools import TOOL_SPECS, Incident, Toolbox, Trace

AGENT_SRC = Path(__file__).resolve().parents[1] / "agent" / "sre_agent"


def test_agent_code_never_touches_chaos_or_admin_token():
    for f in AGENT_SRC.glob("*.py"):
        text = f.read_text()
        assert "/admin/chaos" not in text, f
        assert "ADMIN_TOKEN" not in text, f
        assert "/admin/reset" not in text, f


def test_histogram_quantile():
    buckets = {0.01: 50, 0.05: 90, 0.1: 100, float("inf"): 100}
    assert telemetry._histogram_quantile(0.5, buckets) == pytest.approx(0.01)
    assert 0.05 < telemetry._histogram_quantile(0.95, buckets) <= 0.1
    assert telemetry._histogram_quantile(0.5, {}) is None


def _scrape(at, reqs, errs, cpu, rss, in_use=0):
    text = f"""
http_requests_total{{route="/x",method="GET",status="200"}} {reqs}
http_requests_total{{route="/x",method="GET",status="500"}} {errs}
http_requests_total{{route="/health",method="GET",status="500"}} 999
http_request_duration_seconds_bucket{{route="/x",le="0.1"}} {reqs + errs}
http_request_duration_seconds_bucket{{route="/x",le="+Inf"}} {reqs + errs}
process_cpu_seconds_total {cpu}
process_resident_memory_bytes {rss}
db_pool_in_use {in_use}
db_pool_max 5
db_pool_waiting 0
downstream_requests_total{{target="payments",outcome="ok"}} {reqs}
downstream_requests_total{{target="payments",outcome="error"}} {errs}
app_info{{version="v1.4.2",service="orders"}} 1
"""
    return telemetry.parse_metrics(text, at)


def test_summarize_rates():
    a = _scrape(100.0, 100, 0, 1.0, 80e6)
    b = _scrape(102.0, 180, 20, 2.0, 140e6, in_use=5)
    s = telemetry.summarize("orders", a, b)
    assert s["requests_per_s"] == 50.0
    assert s["error_rate_5xx"] == 0.2          # /health errors are ignored
    assert s["cpu_cores_used"] == 0.5
    assert s["memory_rss_mb"] == 140 and s["memory_growth_mb_per_min"] == 1800.0
    assert s["db_pool"] == {"in_use": 5, "max": 5, "waiting": 0}
    assert s["downstream_calls"]["payments"]["error_rate"] == 0.2
    assert s["version"] == "v1.4.2"
    assert "metrics_scrape" in telemetry.summarize("orders", None, b)


def test_read_logs_groups_and_windows(tmp_path):
    now = time.time()
    lines = [
        {"ts": now - 500, "level": "ERROR", "msg": "old error", "error": "x"},
        {"ts": now - 10, "level": "INFO", "msg": "fine"},
    ] + [{"ts": now - 5 + i * 0.1, "level": "ERROR", "msg": "request failed", "error": f"PoolTimeout after {i}.00 sec"} for i in range(7)]
    (tmp_path / "orders.log").write_text("\n".join(json.dumps(l) for l in lines) + "\nnot json\n")
    out = telemetry.read_logs(str(tmp_path), "orders", since=now - 60)
    assert out["matching_lines"] == 7
    assert len(out["groups"]) == 1 and out["groups"][0]["count"] == 7


class FakeMetrics:
    def summary(self, service):
        return {"service": service, "cpu_cores_used": 0.1}


def _toolbox(tmp_path, approver=lambda p: True):
    cfg = AgentConfig(service_urls={s: "http://127.0.0.1:9" for s in ("users", "orders", "payments")}, log_dir=str(tmp_path),
                      evidence_gate=False)  # the gate has its own tests in test_evidence.py
    inc = Incident("t1", "test alert", time.time() - 60)
    tr = Trace(inc, "test")
    return cfg, inc, tr, Toolbox(cfg, inc, tr, approver, FakeMetrics())


def test_toolbox_errors_are_results_not_crashes(tmp_path):
    _, _, tr, tb = _toolbox(tmp_path)
    assert "error" in tb.call("no_such_tool", {})
    assert "error" in tb.call("get_service_metrics", {"wrong": 1})
    assert "error" in tb.call("submit_diagnosis", {"root_cause_service": "mars", "fault_type": "none", "summary": "", "confidence": 1})
    assert not tb.done and len(tr.steps) == 3


def test_rejected_remediation_does_not_execute(tmp_path):
    _, _, tr, tb = _toolbox(tmp_path, approver=lambda p: False)
    r = tb.call("propose_remediation", {"service": "users", "action": "restart", "reason": "test"})
    assert r["approved"] is False and "result" not in r
    assert tr.remediations[0]["approved"] is False


def test_tool_specs_are_valid_json_schema_shapes():
    names = [t["name"] for t in TOOL_SPECS]
    assert len(names) == len(set(names))
    for t in TOOL_SPECS:
        assert t["parameters"]["type"] == "object" and set(t["parameters"]["required"]) <= set(t["parameters"]["properties"])


def test_llm_loop_with_scripted_provider(tmp_path):
    cfg, inc, _, _ = _toolbox(tmp_path)
    provider = ScriptedProvider([
        "Let me look.",  # no tool calls -> loop nudges once
        [("get_service_metrics", {"service": "users"}), ("get_service_metrics", {"service": "orders"})],
        [("propose_remediation", {"service": "users", "action": "escalate", "reason": "test"})],
        [("submit_diagnosis", {"root_cause_service": "users", "fault_type": "memory_leak", "summary": "s", "confidence": 0.9})],
    ])
    tr = run_llm_agent(provider, inc, cfg, metrics=FakeMetrics()).to_dict()
    assert tr["error"] is None
    assert tr["diagnosis"]["fault_type"] == "memory_leak"
    assert [s["tool"] for s in tr["steps"]] == ["get_service_metrics", "get_service_metrics", "propose_remediation", "submit_diagnosis"]
    assert tr["remediations"][0]["result"]["ok"] is True  # escalate needs no service call
    assert len(provider.seen_results[0]) == 2  # both parallel results returned in one message


def test_llm_loop_step_limit(tmp_path):
    cfg, inc, _, _ = _toolbox(tmp_path)
    cfg.max_steps = 3
    provider = ScriptedProvider([[("get_dependency_graph", {})]] * 10)
    tr = run_llm_agent(provider, inc, cfg, metrics=FakeMetrics())
    assert "step limit" in tr.error and tr.diagnosis is None


def test_llm_loop_records_provider_errors(tmp_path):
    cfg, inc, _, _ = _toolbox(tmp_path)

    class Broken(ScriptedProvider):
        def conversation(self, system, tools):
            raise RuntimeError("no credentials")
    tr = run_llm_agent(Broken([]), inc, cfg, metrics=FakeMetrics())
    assert "no credentials" in tr.error


def test_anthropic_conversation_replays_content_unchanged():
    blocks = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text="checking"),
              SimpleNamespace(type="tool_use", id="tu1", name="list_services", input={})]
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(content=blocks, stop_reason="tool_use", usage=SimpleNamespace(input_tokens=10, output_tokens=5))
    p = SimpleNamespace(model="claude-opus-5-5", effort="medium", FALLBACK_MODELS={"claude-opus-5-5"},
                        client=SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create))))
    conv = _AnthropicConversation(p, "sys", [])
    turn = conv.send_user("alert")
    assert turn.text == "checking" and turn.tool_calls[0].name == "list_services"
    conv.send_tool_results([(turn.tool_calls[0], "{}")])
    msgs = calls[-1]["messages"]
    assert msgs[1] == {"role": "assistant", "content": blocks}  # thinking block passed back as-is
    assert msgs[2]["content"][0] == {"type": "tool_result", "tool_use_id": "tu1", "content": "{}"}
    assert calls[0]["fallbacks"] == "default"


def test_openai_conversation_handles_tool_calls_and_bad_json():
    tc = SimpleNamespace(id="c1", function=SimpleNamespace(name="get_service_metrics", arguments='{"service": "users"}'),
                         model_dump=lambda: {"id": "c1", "type": "function"})
    bad = SimpleNamespace(id="c2", function=SimpleNamespace(name="x", arguments="{oops"), model_dump=lambda: {"id": "c2"})
    msg = SimpleNamespace(content=None, tool_calls=[tc, bad])
    resp = SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="tool_calls")],
                           usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3))
    p = SimpleNamespace(model="m", client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **k: resp))))
    conv = _OpenAIConversation(p, "sys", [])
    turn = conv.send_user("alert")
    assert turn.tool_calls[0].args == {"service": "users"}
    assert "_unparseable_arguments" in turn.tool_calls[1].args
    conv.send_tool_results([(turn.tool_calls[0], "r1"), (turn.tool_calls[1], "r2")])
    assert [m["role"] for m in conv.messages] == ["system", "user", "assistant", "tool", "tool", "assistant"]


def test_diagnosis_without_remediation_is_sent_back_once(tmp_path):
    cfg, inc, _, _ = _toolbox(tmp_path)
    submit = ("submit_diagnosis", {"root_cause_service": "postgres", "fault_type": "db_slow", "summary": "s"})
    provider = ScriptedProvider([
        [submit],  # skipped the escalation: rejected with a reminder
        [("propose_remediation", {"service": "postgres", "action": "escalate", "reason": "slow queries everywhere"})],
        [submit],
    ])
    tr = run_llm_agent(provider, inc, cfg, metrics=FakeMetrics()).to_dict()
    assert tr["error"] is None and tr["diagnosis"]["fault_type"] == "db_slow"
    assert "escalate" in tr["steps"][0]["result"]["error"]
    assert [r["action"] for r in tr["remediations"]] == ["escalate"]


def test_reminder_is_not_repeated_and_none_needs_no_remediation(tmp_path):
    cfg, inc, _, _ = _toolbox(tmp_path)
    stubborn = ScriptedProvider([[("submit_diagnosis", {"root_cause_service": "users", "fault_type": "memory_leak"})]] * 2)
    tr = run_llm_agent(stubborn, inc, cfg, metrics=FakeMetrics()).to_dict()
    assert tr["diagnosis"]["fault_type"] == "memory_leak" and tr["remediations"] == []  # accepted the second time
    quiet = ScriptedProvider([[("submit_diagnosis", {"root_cause_service": "none", "fault_type": "none"})]])
    tr = run_llm_agent(quiet, inc, cfg, metrics=FakeMetrics()).to_dict()
    assert tr["diagnosis"]["fault_type"] == "none" and len(tr["steps"]) == 1


def test_memory_growth_is_a_trend_not_two_readings():
    from sre_agent.telemetry import memory_growth
    # 2 MB of buffering in one 2 s step, then flat: two readings say 60 MB/min, the trend far less.
    flat_then_bump = [(0, 80e6), (2, 80e6), (4, 80e6), (6, 82e6), (8, 82e6), (10, 82e6)]
    growth, span = memory_growth(flat_then_bump)
    assert span == 10 and growth < 20
    leak = [(t, 80e6 + t * 3e6) for t in range(0, 12, 2)]  # 3 MB/s = 180 MB/min
    assert memory_growth(leak)[0] == 180.0
    assert memory_growth([(0, 1e8)]) == (0.0, 0.0)


def test_scrape_metrics_history_resets_on_restart():
    from sre_agent.config import AgentConfig
    from sre_agent.telemetry import Scrape, ScrapeMetrics
    m = ScrapeMetrics(AgentConfig())
    for t, mb in [(0, 300), (2, 320), (4, 340), (6, 70)]:  # restart at t=6 drops RSS
        m._remember("orders", Scrape(t, [("process_resident_memory_bytes", {}, mb * 1e6)]))
    assert list(m._rss["orders"]) == [(6, 70e6)]
    for t in range(8, 140, 2):
        m._remember("orders", Scrape(t, [("process_resident_memory_bytes", {}, 70e6)]))
    assert m._rss["orders"][0][0] >= 138 - 60  # only the last minute is kept


class FakeApps:
    """A Deployment that rolls out over a few polls after its pod template is patched."""

    def __init__(self, polls_to_ready=2, refuse=False):
        self.generation, self.observed, self.polls_left = 3, 3, None
        self.polls_to_ready, self.refuse, self.patches = polls_to_ready, refuse, []

    def read_namespaced_deployment(self, name, ns):
        from types import SimpleNamespace as NS
        if self.polls_left is not None:
            self.polls_left -= 1
            if self.polls_left <= 0:
                self.observed = self.generation
        rolling = self.observed < self.generation
        status = NS(observed_generation=self.observed, replicas=2 if rolling else 1,
                    updated_replicas=0 if rolling else 1, ready_replicas=1)
        return NS(metadata=NS(generation=self.generation), spec=NS(replicas=1), status=status)

    def patch_namespaced_deployment(self, name, ns, body):
        if self.refuse:
            raise PermissionError("deployments.apps is forbidden")
        self.patches.append((name, ns, body))
        self.generation += 1
        self.polls_left = self.polls_to_ready


def test_k8s_restart_is_a_rollout_restart_and_waits_for_ready():
    from sre_agent.config import AgentConfig
    from sre_agent.tools import restart_deployment
    api = FakeApps(polls_to_ready=3)
    out = restart_deployment(AgentConfig(), "orders", api=api, poll_s=0)
    assert out["ok"], out
    (name, ns, body), = api.patches
    assert (name, ns) == ("orders", "ai-sre-agent")
    annotations = body["spec"]["template"]["metadata"]["annotations"]
    assert list(annotations) == ["kubectl.kubernetes.io/restartedAt"]  # only the template stamp: image unchanged
    assert api.observed == api.generation


def test_k8s_restart_reports_refusal_and_timeout():
    from sre_agent.config import AgentConfig
    from sre_agent.tools import restart_deployment
    refused = restart_deployment(AgentConfig(), "orders", api=FakeApps(refuse=True), poll_s=0)
    assert not refused["ok"] and "forbidden" in refused["detail"]
    stuck = restart_deployment(AgentConfig(), "orders", api=FakeApps(polls_to_ready=10**9), timeout=0.05, poll_s=0.01)
    assert not stuck["ok"] and "not ready" in stuck["detail"]


def test_k8s_backend_is_used_for_restart_only(monkeypatch):
    from sre_agent import tools
    from sre_agent.config import AgentConfig
    calls = []
    monkeypatch.setattr(tools, "restart_deployment", lambda cfg, s: calls.append(s) or {"ok": True})
    monkeypatch.setenv("REMEDIATION_BACKEND", "k8s")
    cfg = AgentConfig()
    assert tools.execute_remediation(cfg, "payments", "restart") == {"ok": True}
    assert tools.execute_remediation(cfg, "payments", "escalate")["ok"] and calls == ["payments"]
    assert not tools.execute_remediation(cfg, "postgres", "restart")["ok"]  # not a managed service


def test_summarize_db_query_p95_uses_only_queries_in_the_window():
    def scrape(at, fast, slow):
        return telemetry.parse_metrics(f"""
db_query_duration_seconds_bucket{{le="0.01"}} {fast}
db_query_duration_seconds_bucket{{le="0.5"}} {fast + slow}
db_query_duration_seconds_bucket{{le="+Inf"}} {fast + slow}
""", at)
    # 1000 fast queries before the window; inside it, 10 fast and 90 slow ones
    s = telemetry.summarize("orders", scrape(100.0, 1000, 0), scrape(102.0, 1010, 90))
    assert 300 < s["db_query_p95_ms"] <= 500
    quiet = telemetry.summarize("orders", scrape(100.0, 5, 0), scrape(102.0, 5, 0))
    assert quiet["db_query_p95_ms"] is None   # no queries ran: unknown, not fast
