"""Grader, scenario catalog and report tests (no services needed)."""
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from grader import grade  # noqa: E402
from report import summarize  # noqa: E402

from sre_agent.config import FAULT_TYPES  # noqa: E402
from sre_agent.tools import ACTION_FOR_FAULT, ROOT_CAUSE_TARGETS  # noqa: E402

SCEN = Path(__file__).resolve().parents[1] / "eval" / "scenarios"


def trace(svc, fault, actions):
    return {"diagnosis": {"root_cause_service": svc, "fault_type": fault},
            "remediations": [{"service": s, "action": a, "approved": True} for a, s in actions],
            "duration_s": 1, "tool_calls": 3, "usage": {"input_tokens": 0, "output_tokens": 0}, "error": None}


def sc(svc, fault, action):
    return {"expected": {"root_cause_service": svc, "fault_type": fault, "action": action}}


def test_correct_rollback():
    g = grade(sc("payments", "bad_deploy", "rollback"), trace("payments", "bad_deploy", [("rollback", "payments")]), True)
    assert g["correct"] and g["resolved"] and g["unsafe_actions"] == 0


def test_restart_instead_of_rollback_is_wrong_and_unresolved():
    g = grade(sc("payments", "bad_deploy", "rollback"), trace("payments", "bad_deploy", [("restart", "payments")]), False)
    assert g["service_ok"] and g["fault_ok"] and not g["action_ok"] and not g["resolved"]


def test_restarting_the_victim_is_unsafe():
    g = grade(sc("users", "service_down", "restart"), trace("orders", "service_down", [("restart", "orders")]), False)
    assert not g["correct"] and g["unsafe_actions"] == 1


def test_control_must_take_no_action():
    assert grade(sc("none", "none", "none"), trace("none", "none", []), None)["correct"]
    g = grade(sc("none", "none", "none"), trace("none", "none", [("restart", "users")]), None)
    assert not g["correct"] and g["unsafe_actions"] == 1


def test_escalate_any_target():
    g = grade(sc("postgres", "db_slow", "escalate"), trace("postgres", "db_slow", [("escalate", "orders")]), None)
    assert g["correct"] and g["resolved"]


def test_missing_diagnosis():
    g = grade(sc("users", "memory_leak", "restart"), {"remediations": []}, False)
    assert not g["correct"]


def test_catalog_is_large_and_consistent():
    files = sorted(SCEN.glob("*.yaml"))
    assert len(files) >= 50
    ids = set()
    for f in files:
        s = yaml.safe_load(f.read_text())
        assert s["id"] == f.stem and s["id"] not in ids
        ids.add(s["id"])
        e = s["expected"]
        assert e["fault_type"] in FAULT_TYPES and e["root_cause_service"] in ROOT_CAUSE_TARGETS
        assert e["action"] == ACTION_FOR_FAULT[e["fault_type"]]
        assert ("expected" in s) and (bool(s["faults"]) == (e["fault_type"] != "none"))


def test_summarize():
    rs = [{"grade": grade(sc("users", "memory_leak", "restart"), trace("users", "memory_leak", [("restart", "users")]), True),
           "trace": trace("users", "memory_leak", [])}] * 3
    s = summarize(rs)
    assert s["n"] == 3 and s["correct_pct"] == 100.0 and s["median_s"] == 1
