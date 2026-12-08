"""eval/hybrid_report.py on synthetic runs: the computed hybrid picks the right source per scenario."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "eval"), str(ROOT / "agent")]
import hybrid_report  # noqa: E402


def _result(sid, correct, answer=None, llm_calls=0, duration=1.0):
    steps = [{"tool": "ml_predict", "result": answer}] if answer else []
    grade = {"service_ok": correct, "fault_ok": correct, "correct": correct, "unsafe_actions": 0 if correct else 1}
    return {"scenario": sid, "grade": grade, "trace": {"steps": steps, "duration_s": duration, "notes": [],
                                                       "usage": {"input_tokens": 100 * llm_calls, "output_tokens": 0, "llm_calls": llm_calls}}}


def _run(agent, started, results):
    return {"agent": agent, "model": "x/m" if agent.startswith("llm") else None, "started": started,
            "settle": 60, "develop": 30, "results": results}


def test_simulate_and_report(tmp_path):
    sure = {"service": "users", "fault": "memory_leak", "confidence": 0.95, "flagged": True}
    unsure = {**sure, "confidence": 0.3}
    ml = _run("ml", "1", [_result("a", True, sure), _result("b", False, unsure)])
    llm = _run("llm:x", "2", [_result("a", False, llm_calls=5, duration=30), _result("b", True, llm_calls=5, duration=30)])
    base = _run("baseline", "3", [_result("a", True), _result("b", False)])
    for i, r in enumerate((ml, llm, base)):
        (tmp_path / f"run_{i}.json").write_text(json.dumps(r))

    sub_ml = {r["scenario"]: r for r in ml["results"]}
    sub_llm = {r["scenario"]: r for r in llm["results"]}
    sim = {x["scenario"]: x for x in hybrid_report.simulate(sub_ml, sub_llm, 0.8)}
    assert sim["a"]["route"] == "ml" and sim["b"]["route"] == "llm"
    assert all(x["grade"]["correct"] for x in sim.values())          # best of both
    assert all(x["route"] == "llm" for x in hybrid_report.simulate(sub_ml, sub_llm, 1.0))

    sys.argv = ["hybrid_report", "--dir", str(tmp_path)]
    assert hybrid_report.main() == 0
    out = json.loads((tmp_path / "hybrid.json").read_text())
    at_08 = next(c for c in out["curve"] if c["threshold"] == 0.8)
    assert at_08["root_cause_pct"] == 100.0 and at_08["llm_share_pct"] == 50.0
    assert out["rows"]["llm"]["llm_calls_per_100"] == 500.0
    assert (tmp_path / "accuracy_vs_threshold.png").exists()
