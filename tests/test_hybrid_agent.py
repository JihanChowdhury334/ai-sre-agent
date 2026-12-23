"""ML-only and hybrid agents: routing and traces. No services, no model, no API key."""
import time

from sre_agent.config import AgentConfig
from sre_agent.ml_agent import decide, run_hybrid_agent, run_ml_agent
from sre_agent.tools import Incident, Trace

SURE_LEAK = {"service": "users", "fault": "memory_leak", "confidence": 0.95, "flagged": True, "anomaly_score": 9.0}


class FakeMetrics:
    def summary(self, service):
        return {"service": service}


def _setup(tmp_path):
    cfg = AgentConfig(service_urls={s: "http://127.0.0.1:9" for s in ("users", "orders", "payments")}, log_dir=str(tmp_path),
                      evidence_gate=False)  # the gate has its own tests in test_evidence.py
    return cfg, Incident("t1", "test alert", time.time() - 30)


def _fake_llm(calls):
    def run(inc):
        calls.append(inc)
        tr = Trace(inc, agent="llm:fake")
        tr.diagnosis = {"root_cause_service": "postgres", "fault_type": "db_slow", "t": 1.0}
        tr.steps.append({"n": 1, "t": 0.5, "tool": "list_services", "args": {}, "ms": 1, "result": {}})
        tr.usage["llm_calls"] = 3
        tr.finished = time.time()
        return tr
    return run


def test_decide():
    assert decide(SURE_LEAK, 0.8) == "ml"
    assert decide({**SURE_LEAK, "confidence": 0.5}, 0.8) == "llm"
    assert decide({**SURE_LEAK, "fault": "none", "service": "none"}, 0.8) == "llm"             # detector disagrees
    assert decide({**SURE_LEAK, "fault": "none", "service": "none", "flagged": False}, 0.8) == "ml"


def test_ml_agent_acts_on_the_model_answer(tmp_path):
    cfg, inc = _setup(tmp_path)
    tr = run_ml_agent(inc, lambda: SURE_LEAK, cfg, approver=lambda p: False).to_dict()
    assert tr["steps"][0]["tool"] == "ml_predict"
    assert tr["remediations"][0]["service"] == "users" and tr["remediations"][0]["action"] == "restart"
    assert tr["diagnosis"]["fault_type"] == "memory_leak" and tr["usage"]["llm_calls"] == 0


def test_ml_agent_none_answer_takes_no_action(tmp_path):
    cfg, inc = _setup(tmp_path)
    tr = run_ml_agent(inc, lambda: {"service": "none", "fault": "none", "confidence": 0.9, "flagged": False}, cfg).to_dict()
    assert tr["remediations"] == [] and tr["diagnosis"]["fault_type"] == "none"


def test_hybrid_uses_ml_when_confident_and_llm_otherwise(tmp_path):
    cfg, inc = _setup(tmp_path)
    calls = []
    tr = run_hybrid_agent(inc, lambda: SURE_LEAK, _fake_llm(calls), 0.8, cfg, approver=lambda p: False).to_dict()
    assert calls == [] and tr["notes"][0] == "route=ml" and tr["diagnosis"]["fault_type"] == "memory_leak"

    tr = run_hybrid_agent(inc, lambda: {**SURE_LEAK, "confidence": 0.4}, _fake_llm(calls), 0.8, cfg).to_dict()
    assert len(calls) == 1 and tr["notes"][0] == "route=llm"
    assert [s["tool"] for s in tr["steps"]] == ["ml_predict", "list_services"]
    assert tr["agent"].startswith("hybrid@0.8->llm") and tr["usage"]["llm_calls"] == 3
    assert tr["diagnosis"]["fault_type"] == "db_slow"


def test_model_failure_is_recorded_not_raised(tmp_path):
    cfg, inc = _setup(tmp_path)

    def broken():
        raise ConnectionError("model service down")
    assert "model service" in run_ml_agent(inc, broken, cfg).error
    calls = []
    run_hybrid_agent(inc, broken, _fake_llm(calls), 0.8, cfg)
    assert len(calls) == 1          # falls back to the LLM agent
