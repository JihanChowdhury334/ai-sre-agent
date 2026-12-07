"""Baseline agent against the live local stack, one fault at a time."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from loadgen import LoadGen  # noqa: E402
from stack import SERVICES, admin  # noqa: E402

from sre_agent.baseline import run_baseline  # noqa: E402
from sre_agent.config import AgentConfig  # noqa: E402
from sre_agent.tools import Incident  # noqa: E402

CASES = [
    ("payments", "bad_deploy", {}, "payments", "bad_deploy", "rollback"),
    ("users", "db_conn_leak", {}, "users", "db_connection_leak", "restart"),
    (None, None, {}, "none", "none", None),
]


@pytest.mark.parametrize("svc,fault,params,want_svc,want_fault,want_action", CASES)
def test_baseline_diagnoses_and_fixes(stack, svc, fault, params, want_svc, want_fault, want_action):
    for s in SERVICES:
        admin(s, "POST", "/admin/reset")
    cfg = AgentConfig(log_dir=stack.log_dir) if stack else AgentConfig()
    with LoadGen(15):
        time.sleep(2)
        start = time.time()
        if fault:
            admin(svc, "POST", "/admin/chaos", {"fault": fault, "params": params})
        time.sleep(10)
        tr = run_baseline(Incident("t", "alert", start), cfg)
    try:
        assert (tr.diagnosis["root_cause_service"], tr.diagnosis["fault_type"]) == (want_svc, want_fault)
        actions = [r["action"] for r in tr.remediations]
        assert actions == ([want_action] if want_action else [])
        if fault:
            assert admin(svc, "GET", "/admin/chaos")["fault"] is None, "remediation should clear the fault"
    finally:
        for s in SERVICES:
            admin(s, "POST", "/admin/reset")
