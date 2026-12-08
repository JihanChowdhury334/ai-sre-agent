"""ml/predict.py: combining the two models, and the routing rule matching the agent's copy."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ml"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from predict import combine, decide  # noqa: E402
from sre_agent.ml_agent import decide as agent_decide  # noqa: E402


def test_combine_makes_service_and_fault_consistent():
    svc = {"users": 0.6, "orders": 0.1, "payments": 0.1, "postgres": 0.1, "none": 0.1}
    assert combine(svc, {"db_slow": 0.9, "none": 0.1}) == {"service": "postgres", "fault": "db_slow", "confidence": 0.1}
    assert combine(svc, {"none": 0.7, "bad_deploy": 0.3})["service"] == "none"
    a = combine({**svc, "none": 0.7, "users": 0.0, "orders": 0.2}, {"cpu_saturation": 0.8, "none": 0.2})
    assert a["service"] == "orders" and a["confidence"] == 0.2   # never 'none'/'postgres' for an app fault


def test_routing_rule_is_the_same_in_ml_and_agent():
    for conf in (0.3, 0.79, 0.8, 0.95):
        for fault in ("none", "memory_leak"):
            for flagged in (True, False):
                a = {"service": "users", "fault": fault, "confidence": conf, "flagged": flagged}
                assert decide(a, 0.8) == agent_decide(a, 0.8)
