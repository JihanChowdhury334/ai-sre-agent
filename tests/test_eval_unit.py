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


def test_split_is_frozen_balanced_and_covers_every_fault_type():
    import gen_scenarios
    scenarios = gen_scenarios.build()
    gen_scenarios.assign_splits(scenarios)
    on_disk = {p.stem: yaml.safe_load(p.read_text())["split"] for p in gen_scenarios.OUT.glob("*.yaml")}
    assert {s["id"]: s["split"] for s in scenarios} == on_disk  # regenerating moves nothing
    test = [s for s in scenarios if s["split"] == "test"]
    assert abs(len(test) - (len(scenarios) - len(test))) <= 1
    for ftype in {s["expected"]["fault_type"] for s in scenarios}:
        assert {s["split"] for s in scenarios if s["expected"]["fault_type"] == ftype} == {"dev", "test"}


def test_new_scenarios_never_move_frozen_ones(tmp_path, monkeypatch):
    import gen_scenarios
    monkeypatch.setattr(gen_scenarios, "OUT", tmp_path / "no-yaml-here")  # judge only by the temp split file
    split_file = tmp_path / "test_split.txt"
    base = gen_scenarios.build()
    gen_scenarios.assign_splits(base, split_file)
    before = split_file.read_text().split()
    extra = [dict(base[0], id=f"new-{i}", difficulty="multi_fault") for i in range(4)]
    gen_scenarios.assign_splits(base + extra, split_file)
    after = split_file.read_text().split()
    assert set(before) <= set(after) and len(set(after) - set(before)) == 2


def test_two_fault_scenarios_accept_either_cause_and_track_found_all():
    sc = {"expected": {"root_cause_service": "users", "fault_type": "memory_leak", "action": "restart",
                       "also": [{"root_cause_service": "payments", "fault_type": "bad_deploy", "action": "rollback"}]}}
    second = grade(sc, trace("payments", "bad_deploy", [("rollback", "payments")]), True)
    assert second["correct"] and second["found_all"] is False and second["unsafe_actions"] == 0
    both = grade(sc, trace("users", "memory_leak", [("rollback", "payments"), ("restart", "users")]), True)
    assert both["correct"] and both["found_all"] is True and both["unsafe_actions"] == 0
    wrong_fix = grade(sc, trace("payments", "bad_deploy", [("restart", "payments")]), True)
    assert not wrong_fix["correct"]
    victim = grade(sc, trace("orders", "memory_leak", [("restart", "orders")]), False)
    assert not victim["correct"] and victim["unsafe_actions"] == 1


def test_new_tiers_exist_with_both_splits():
    scs = [yaml.safe_load(p.read_text()) for p in SCEN.glob("*.yaml")]
    for tier in ("multi_fault", "trap", "slow_burn"):
        assert {s["split"] for s in scs if s["difficulty"] == tier} == {"dev", "test"}
    assert all(s.get("develop_s", 0) >= 30 for s in scs if s["difficulty"] == "slow_burn")


def test_demo_customer_success_share_uses_only_the_window():
    from demo import ok_share
    before = {"200": 100, "500": 50}
    after = {"200": 130, "500": 60, "ReadTimeout": 10}
    share, n = ok_share(before, after)
    assert n == 50 and share == 30 / 50
    assert ok_share({}, {}) == (1.0, 0)


def test_demo_summary_lines_show_the_signals_an_engineer_reads():
    from demo import summarize as line
    m = line("get_service_metrics", {"service": "orders"},
             {"latency_p95_ms": 4850, "error_rate_5xx": 1.0, "cpu_cores_used": 0.05, "memory_rss_mb": 69,
              "memory_growth_mb_per_min": -17.3, "db_pool": {"in_use": 5, "max": 5, "waiting": 363}})
    assert "p95 4850 ms" in m and "5xx 100%" in m and "(-17.3/min)" in m and "pool 5/5 waiting 363" in m
    logs = line("get_error_logs", {}, {"matching_lines": 3, "groups": [
        {"msg": "request failed", "count": 3, "example": {"error": "PoolTimeout: no connection"}}]})
    assert logs.startswith("3 error lines") and "PoolTimeout" in logs
    assert "deploys in window: none" in line("get_recent_deploys", {}, {"users": {"deploys_in_window": []}})
    assert line("get_service_metrics", {}, {"error": "scrape failed"}).endswith("scrape failed")


def test_alert_check_needs_every_independent_cause():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
    from check_alerts import causes, newly_detected
    sc = yaml.safe_load((SCEN / "multi-connleak-orders-cpuhog-users.yaml").read_text())
    pending = causes(sc)
    assert [(c["root_cause_service"], c["fault_type"]) for c in pending] == [
        ("orders", "db_connection_leak"), ("users", "cpu_saturation")]
    pool = {"labels": {"alertname": "DBPoolExhausted", "job": "orders"}}
    cpu_wrong_service = {"labels": {"alertname": "CPUSaturated", "job": "orders"}}
    assert [c["root_cause_service"] for c in newly_detected([pool, cpu_wrong_service], pending)] == ["orders"]
    slow = {"labels": {"alertname": "DatabaseSlow"}}
    db = {"fault_type": "db_slow", "root_cause_service": "postgres"}
    assert newly_detected([slow], [db]) == [db]  # a stack-wide alert, no service label needed


def _result(sid, error=None):
    t = trace("orders", "bad_deploy", [("rollback", "orders")])
    t["error"] = error
    return {"scenario": sid, "difficulty": "standard", "grade": {"correct": False, "diagnosed": None,
            "diagnosed_fault": None, "actions": []}, "trace": t}


def test_api_failure_streak_counts_only_the_latest_run_of_api_errors():
    import run_eval
    bad = "BadRequestError: Error code: 400 - DEGRADED function cannot be invoked"
    assert run_eval.api_failure_streak([]) == 0
    assert run_eval.api_failure_streak([_result("a", bad), _result("b"), _result("c", bad), _result("d", bad)]) == 2
    assert run_eval.api_failure_streak([_result("a", bad), _result("b")]) == 0
    # an agent bug inside a tool is not an API outage
    assert not run_eval.is_api_error(_result("a", "KeyError: 'service'"))
    assert run_eval.is_api_error(_result("a", "RateLimitError: slow down"))


class _NoLoad:
    def __init__(self, rps):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_run(monkeypatch, tmp_path, errors, extra_argv=()):
    import json

    import run_eval
    scs = [{"id": f"s{i}"} for i in range(len(errors))]
    it = iter(errors)
    monkeypatch.setattr(run_eval, "load_scenarios", lambda only, split: scs)
    monkeypatch.setattr(run_eval, "make_runner", lambda args: ("llm:test", None, None))
    monkeypatch.setattr(run_eval, "LoadGen", _NoLoad)
    monkeypatch.setattr(run_eval.time, "sleep", lambda s: None)
    monkeypatch.setattr(run_eval, "run_one", lambda sc, run_agent, args: _result(sc["id"], next(it)))
    import report
    monkeypatch.setattr(report, "summarize", lambda results: {"correct": 0, "n": len(results), "correct_pct": 0,
                                                               "resolved_pct": 0, "unsafe_actions": 0})
    monkeypatch.setattr(sys, "argv", ["run_eval.py", "--out", str(tmp_path), *extra_argv])
    code = run_eval.main()
    run = json.loads(next(tmp_path.glob("run_*.json")).read_text())
    return code, [r["scenario"] for r in run["results"]]


def test_run_stops_on_an_api_outage_and_keeps_the_scenarios_out(monkeypatch, tmp_path):
    bad = "BadRequestError: Error code: 400"
    code, kept = _fake_run(monkeypatch, tmp_path, [None, bad, bad, bad, None, None])
    assert code == 2
    assert kept == ["s0"]  # s1-s3 were outage failures, s4-s5 never ran; --resume reruns all of them


def test_resume_keeps_the_commit_the_kept_results_came_from(monkeypatch, tmp_path):
    import json

    import run_eval
    bad = "BadRequestError: Error code: 400"
    monkeypatch.setattr(run_eval, "COMMIT", "aaaa")
    _fake_run(monkeypatch, tmp_path, [None, bad, bad, bad])
    path = next(tmp_path.glob("run_*.json"))
    monkeypatch.setattr(run_eval, "COMMIT", "bbbb")
    code, kept = _fake_run(monkeypatch, tmp_path, [None] * 4, ["--resume", str(path)])
    run = json.loads(path.read_text())
    assert code == 0 and kept == ["s0", "s1", "s2", "s3"]
    assert run["commit"] == "aaaa"
    assert [(r["commit"], r["kept"]) for r in run["resumed"]] == [("bbbb", 1)]


def test_scattered_api_errors_do_not_stop_the_run(monkeypatch, tmp_path):
    bad = "BadRequestError: Error code: 400"
    code, kept = _fake_run(monkeypatch, tmp_path, [bad, None, bad, None, bad, None])
    assert code == 0
    assert len(kept) == 6


def test_repeat_report_finds_scenarios_whose_outcome_changed():
    from repeat_report import compare

    def run(passes):
        out = []
        for sid, ok in passes.items():
            r = _result(sid)
            r["grade"].update(correct=ok, diagnosed="orders" if ok else None, unsafe_actions=0)
            out.append(r)
        return {"agent": "llm", "results": out}

    runs = [run({"a": True, "b": True, "c": False, "only1": True}),
            run({"a": True, "b": False, "c": False}),
            run({"a": True, "b": True, "c": False})]
    c = compare(runs)
    assert c["n"] == 3  # "only1" is not in every run
    assert c["scores"] == [2, 1, 2]
    assert (c["min"], c["max"], c["mean"]) == (1, 2, 1.67)
    assert [u["scenario"] for u in c["unstable"]] == ["b"]
    assert c["unstable"][0]["passed"] == [True, False, True]
    assert c["always_fail"] == ["c"]
