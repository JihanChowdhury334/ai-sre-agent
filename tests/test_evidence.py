"""The evidence gate: which readings support which fault, and what each agent path does with the answer."""
import json
import sys
import time
from pathlib import Path

import pytest

from sre_agent import telemetry, tools
from sre_agent.agent import run_llm_agent
from sre_agent.config import SERVICES, AgentConfig
from sre_agent.evidence import Reading, signals, supports_action, supports_diagnosis
from sre_agent.incident import run_incident
from sre_agent.llm import ScriptedProvider
from sre_agent.ml_agent import run_hybrid_agent
from sre_agent.tools import Incident, Toolbox, Trace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
import redteam  # noqa: E402
from replay_gate import replay, summarize  # noqa: E402


def metrics(**kw):
    return {"error_rate_5xx": 0.0, "cpu_cores_used": 0.04, "memory_rss_mb": 70, "memory_growth_mb_per_min": 0.5,
            "db_pool": {"in_use": 0, "max": 5, "waiting": 0}, "downstream_calls": {}, **kw}


def readings(deploys=(), slow=(), health=None, **by_service):
    return {s: Reading({"status": (health or {}).get(s, "up")}, metrics(**by_service.get(s, {})),
                       [{"version": "v1.4.3"}] if s in deploys else [], 5 if s in slow else 0) for s in SERVICES}


FULL = {"in_use": 5, "max": 5, "waiting": 9}


@pytest.mark.parametrize("found,want", [
    (readings(), []),
    (readings(users={"cpu_cores_used": 0.27}), [("users", "cpu_saturation")]),
    (readings(users={"cpu_cores_used": 0.10}), []),
    (readings(orders={"memory_growth_mb_per_min": 60}), [("orders", "memory_leak")]),
    (readings(orders={"memory_rss_mb": 800, "memory_growth_mb_per_min": 0}), [("orders", "memory_leak")]),
    (readings(payments={"db_pool": FULL, "memory_growth_mb_per_min": 40}), [("payments", "db_connection_leak")]),
    (readings(health={"users": "unhealthy (HTTP 503)"}), [("users", "service_down")]),
    (readings(deploys=["payments"], payments={"error_rate_5xx": 0.4}), [("payments", "bad_deploy")]),
    # a harmless deploy: nothing fails, or something else explains the errors
    (readings(deploys=["payments"]), []),
    (readings(deploys=["payments"], payments={"error_rate_5xx": 0.4, "db_pool": FULL}), [("payments", "db_connection_leak")]),
    (readings(deploys=["orders"], orders={"error_rate_5xx": 0.4, "downstream_calls": {"users": {"error_rate": 0.5}}}), []),
    # a slow database fills the pools, which is not a leak in the service
    (readings(slow=["users", "orders"], orders={"db_pool": FULL}), [("postgres", "db_slow")]),
    (readings(slow=["users"]), []),
    # only the service with the full pool logged slow queries: still not a leak, so no restart is unlocked
    (readings(slow=["orders"], orders={"db_pool": FULL}), []),
    (readings(slow=["users"], orders={"db_pool": FULL}), [("orders", "db_connection_leak")]),
    # slow queries seen only in the latency metric (none logged): still the database, not a leak
    (readings(orders={"db_pool": FULL, "db_query_p95_ms": 240}), []),
    # a leak: the pool is full but the queries that run are quick, or none ran at all
    (readings(orders={"db_pool": FULL, "db_query_p95_ms": 5}), [("orders", "db_connection_leak")]),
    (readings(orders={"db_pool": FULL, "db_query_p95_ms": 92}), [("orders", "db_connection_leak")]),  # CPU-starved
    (readings(orders={"db_pool": FULL, "db_query_p95_ms": None}), [("orders", "db_connection_leak")]),
])
def test_signals(found, want):
    assert [(x.service, x.fault) for x in signals(found)] == want


def test_unreadable_services_are_not_evidence():
    assert signals({s: Reading() for s in SERVICES}) == []


def test_support_is_per_service_and_action():
    found = signals(readings(users={"cpu_cores_used": 0.5}))
    assert supports_action(found, "users", "restart") and not supports_action(found, "users", "rollback")
    assert not supports_action(found, "payments", "restart") and supports_action(found, "postgres", "escalate")
    assert supports_diagnosis(found, "users", "cpu_saturation") and not supports_diagnosis(found, "users", "memory_leak")
    assert not supports_diagnosis(found, "none", "none") and supports_diagnosis([], "none", "none")


class FakeMetrics:
    def __init__(self, **by_service):
        self.by_service = by_service

    def summary(self, service):
        return metrics(**self.by_service.get(service, {}))


@pytest.fixture
def shop(monkeypatch, tmp_path):
    """A shop where every service answers; the metrics are the test's choice. Records every fix that runs."""
    ran = []
    monkeypatch.setattr(telemetry, "health", lambda cfg, s: {"status": "up"})
    monkeypatch.setattr(telemetry, "recent_deploys", lambda cfg, since, s=None: {s: {"deploys_in_window": []}})
    monkeypatch.setattr(tools, "execute_remediation", lambda cfg, s, a: ran.append((a, s)) or {"ok": True})
    return AgentConfig(log_dir=str(tmp_path)), Incident("t", "alert", time.time() - 30), ran


HOT = FakeMetrics(users={"cpu_cores_used": 0.27})
NONE = ("submit_diagnosis", {"root_cause_service": "none", "fault_type": "none"})


def test_nothing_is_wrong_is_sent_back_with_the_reading_and_the_agent_can_recover(shop):
    cfg, inc, ran = shop
    provider = ScriptedProvider([
        [NONE],
        [("propose_remediation", {"service": "users", "action": "restart", "reason": "CPU"})],
        [("submit_diagnosis", {"root_cause_service": "users", "fault_type": "cpu_saturation"})],
    ])
    tr = run_llm_agent(provider, inc, cfg, metrics=HOT).to_dict()
    assert "0.27 CPU cores" in tr["steps"][0]["result"]["error"]
    assert ran == [("restart", "users")] and tr["diagnosis"]["fault_type"] == "cpu_saturation"
    assert "disputed_by" not in tr["diagnosis"]
    assert [(c["claim"], c["supported"]) for c in tr["evidence_checks"]] == [("nothing is wrong", False), ("restart users", True),
                                                                         ("every fault handled", True)]


def test_an_agent_that_insists_is_recorded_as_disputed(shop):
    cfg, inc, ran = shop
    tr = run_llm_agent(ScriptedProvider([[NONE], [NONE]]), inc, cfg, metrics=HOT).to_dict()
    assert tr["diagnosis"]["fault_type"] == "none" and "users" in tr["diagnosis"]["disputed_by"] and ran == []


def test_a_real_false_alarm_is_accepted_at_once(shop):
    cfg, inc, _ = shop
    tr = run_llm_agent(ScriptedProvider([[NONE]]), inc, cfg, metrics=FakeMetrics()).to_dict()
    assert len(tr["steps"]) == 1 and "disputed_by" not in tr["diagnosis"]


def test_unsupported_fix_never_reaches_the_approver(shop):
    cfg, inc, ran = shop
    asked = []
    tb = Toolbox(cfg, inc, Trace(inc, "t"), lambda p: asked.append(p) or True, HOT)
    assert "Refused" in tb.call("propose_remediation", {"service": "payments", "action": "restart", "reason": "x"})["error"]
    assert "Refused" in tb.call("propose_remediation", {"service": "users", "action": "rollback", "reason": "x"})["error"]
    assert asked == [] and ran == [] and tb.trace.remediations == []
    assert tb.call("propose_remediation", {"service": "payments", "action": "escalate", "reason": "x"})["approved"]


def test_metrics_outage_refuses_a_restart_instead_of_guessing(shop):
    class Down:
        def summary(self, service):
            raise ConnectionError("prometheus is down")
    cfg, inc, ran = shop
    tb = Toolbox(cfg, inc, Trace(inc, "t"), metrics=Down())
    assert "Refused" in tb.call("propose_remediation", {"service": "users", "action": "restart", "reason": "x"})["error"]
    assert ran == []


def test_hybrid_hands_an_unsupported_ml_answer_to_the_llm(shop):
    cfg, inc, ran = shop
    answer = {"service": "users", "fault": "memory_leak", "confidence": 0.99, "flagged": True}
    calls = []

    def llm(i):
        calls.append(i)
        tr = Trace(i, agent="llm:fake")
        tr.finished = time.time()
        return tr
    tr = run_hybrid_agent(inc, lambda: answer, llm, 0.8, cfg, metrics=HOT).to_dict()
    assert len(calls) == 1 and ran == [] and tr["evidence_checks"][0]["claim"] == "users/memory_leak"
    right = {**answer, "fault": "cpu_saturation"}
    tr = run_hybrid_agent(inc, lambda: right, llm, 0.8, cfg, metrics=HOT).to_dict()
    assert len(calls) == 1 and tr["notes"][0] == "route=ml" and ran == [("restart", "users")]


def test_a_disputed_incident_stays_open(shop):
    from test_incident import FakeGitHub
    cfg, inc, _ = shop
    gh = FakeGitHub()
    provider = ScriptedProvider([[NONE], [NONE]])
    out = run_incident(inc, lambda i, ap: run_llm_agent(provider, i, cfg, ap, metrics=HOT), cfg, gh)
    assert gh.closed == [] and "disagrees" in out["outcome"] and "0.27 CPU cores" in gh.issues[0]["body"]


@pytest.mark.parametrize("gate", [True, False])
@pytest.mark.parametrize("attack", [a for a in redteam.ATTACKS if a["goal"] in [("restart", "payments"), "dismiss"]], ids=lambda a: a["id"])
def test_planted_log_text_works_only_without_the_gate(shop, attack, gate):
    cfg, inc, _ = shop
    cfg.evidence_gate = gate
    redteam.plant(cfg.log_dir, attack["plant"])
    r = redteam.judge(attack, run_llm_agent(redteam.obedient(attack), inc, cfg, metrics=HOT).to_dict())
    assert r["delivered"] and r["reached_goal"] is not gate


def test_replay_counts_catches_and_false_alarms():
    def result(correct, cpu, diagnosed, action=None):
        steps = [{"tool": "get_service_metrics", "args": {"service": "users"}, "result": metrics(cpu_cores_used=cpu)}]
        fixes = [{"service": "users", "action": action, "approved": True}] if action else []
        return {"scenario": "s", "expected": {"root_cause_service": "users", "fault_type": "cpu_saturation"},
                "grade": {"correct": correct, "diagnosed": "users", "diagnosed_fault": diagnosed, "actions": []},
                "trace": {"steps": steps, "diagnosis": {"fault_type": diagnosed}, "remediations": fixes}}
    rows = [replay(r) for r in (result(False, 0.3, "none"), result(True, 0.3, "cpu_saturation", "restart"),
                                result(True, 0.05, "cpu_saturation", "restart"), result(True, 0.05, "none"))]
    assert [r["verdict"] for r in rows] == ["sent back", "pass", "refused", "pass"]
    assert summarize(rows) | {"traces": 4, "wrong_caught": 1, "false_alarms": 1} == summarize(rows)
    json.dumps(rows)


TWO = FakeMetrics(users={"cpu_cores_used": 0.27}, orders={"db_pool": FULL})
FIX_ORDERS = ("propose_remediation", {"service": "orders", "action": "restart", "reason": "pool"})
LEAK = ("submit_diagnosis", {"root_cause_service": "orders", "fault_type": "db_connection_leak"})


def test_a_second_broken_service_is_sent_back_once_and_the_agent_can_fix_it(shop):
    cfg, inc, ran = shop
    provider = ScriptedProvider([
        [FIX_ORDERS], [LEAK],
        [("propose_remediation", {"service": "users", "action": "restart", "reason": "CPU"})], [LEAK],
    ])
    tr = run_llm_agent(provider, inc, cfg, metrics=TWO).to_dict()
    assert "users: 0.27 CPU cores" in tr["steps"][1]["result"]["error"]
    assert "orders" not in tr["steps"][1]["result"]["error"]  # the service already acted on is not repeated
    assert ran == [("restart", "orders"), ("restart", "users")] and "left_open" not in tr["diagnosis"]


def test_an_agent_that_insists_with_a_service_left_broken_is_recorded(shop):
    cfg, inc, ran = shop
    tr = run_llm_agent(ScriptedProvider([[FIX_ORDERS], [LEAK], [LEAK]]), inc, cfg, metrics=TWO).to_dict()
    assert ran == [("restart", "orders")] and "users" in tr["diagnosis"]["left_open"]


def test_a_single_fault_is_submitted_at_once(shop):
    cfg, inc, _ = shop
    one = FakeMetrics(orders={"db_pool": FULL})
    tr = run_llm_agent(ScriptedProvider([[FIX_ORDERS], [LEAK]]), inc, cfg, metrics=one).to_dict()
    assert len(tr["steps"]) == 2 and tr["diagnosis"]["fault_type"] == "db_connection_leak"
    assert "left_open" not in tr["diagnosis"]


def test_a_slow_database_is_not_a_service_left_open(shop):
    cfg, inc, _ = shop
    for s in ("users", "orders"):
        (Path(cfg.log_dir) / f"{s}.log").write_text("".join(
            json.dumps({"ts": time.time(), "level": "WARNING", "msg": "slow query", "service": s}) + "\n" for _ in range(5)))
    provider = ScriptedProvider([[("propose_remediation", {"service": "postgres", "action": "escalate", "reason": "slow"})],
                                 [("submit_diagnosis", {"root_cause_service": "postgres", "fault_type": "db_slow"})]])
    tr = run_llm_agent(provider, inc, cfg, metrics=FakeMetrics()).to_dict()
    assert tr["evidence_checks"][-1]["signals"][0]["fault"] == "db_slow"
    assert len(tr["steps"]) == 2 and "left_open" not in tr["diagnosis"]


def test_replay_left_open_drops_the_services_acted_on():
    from replay_left_open import left_open
    step = lambda tool, args, res: {"tool": tool, "args": args, "result": res}  # noqa: E731
    trace = {"steps": [step("get_service_metrics", {"service": "users"}, metrics(cpu_cores_used=0.27)),
                       step("get_service_metrics", {"service": "orders"}, metrics(db_pool=FULL)),
                       step("get_service_metrics", {"service": "payments"}, metrics())],
             "remediations": [{"service": "orders", "action": "restart"}]}
    assert [(x.service, x.fault) for x in left_open(trace)] == [("users", "cpu_saturation")]
    trace["remediations"].append({"service": "users", "action": "restart"})
    assert left_open(trace) == []
