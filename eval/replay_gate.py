"""Replay recorded agent runs through the evidence gate: what would it have changed? No services, no API key.

    python eval/replay_gate.py --split dev
    python eval/replay_gate.py --split test --out results/gate/replay_test.json

Each trace holds the readings the agent saw. For every trace this asks, using only the readings taken before
the agent's first fix:
    - was "nothing is wrong" submitted while a reading was out of range?     (the gate sends it back)
    - was the first restart or rollback unsupported by the readings?         (the gate refuses it)
and compares that with the graded outcome. A send-back or refusal on a trace that was right is a false alarm.

A replay cannot say what the agent would have answered next. It shows where the gate steps in, not a new score.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from sre_agent import evidence  # noqa: E402


def readings_from_trace(trace: dict) -> dict[str, evidence.Reading]:
    """The readings up to the first proposed fix, rebuilt from the recorded tool results."""
    r = evidence.empty()
    for step in trace["steps"]:
        res, svc = step["result"], step["args"].get("service")
        if step["tool"] == "propose_remediation":
            break
        if not isinstance(res, dict) or "error" in res:
            continue
        if step["tool"] == "list_services":
            for s in r:
                r[s].health = res[s]
        elif step["tool"] == "get_service_metrics" and svc in r:
            r[svc].metrics = res
        elif step["tool"] == "get_error_logs" and svc in r:
            r[svc].slow_queries = evidence.slow_query_lines(res)
        elif step["tool"] == "get_recent_deploys":
            for s, d in res.items():
                r[s].deploys = d.get("deploys_in_window")
    return r


def replay(result: dict) -> dict:
    trace, g = result["trace"], result["grade"]
    readings = readings_from_trace(trace)
    found = evidence.signals(readings)
    first = next((x for x in trace["remediations"] if x["action"] in evidence.FIXED_BY), None)
    read = [s for s, r in readings.items() if r.metrics]
    verdict = "pass"
    if (trace.get("diagnosis") or {}).get("fault_type") == "none" and found:
        verdict = "sent back"
    elif first and not evidence.supports_action(found, first["service"], first["action"]):
        verdict = "refused" if first["service"] in read else "not read"
    return {"scenario": result["scenario"], "correct": g["correct"], "verdict": verdict,
            "answer": f"{g['diagnosed']}/{g['diagnosed_fault']}", "actions": g["actions"],
            "expected": f"{result['expected']['root_cause_service']}/{result['expected']['fault_type']}",
            "signals": [x.to_dict() for x in found]}


def summarize(rows: list[dict]) -> dict:
    stepped_in = [r for r in rows if r["verdict"] in ("sent back", "refused")]
    wrong = [r for r in rows if not r["correct"]]
    return {"traces": len(rows), "wrong": len(wrong), "wrong_caught": sum(not r["correct"] for r in stepped_in),
            "right": len(rows) - len(wrong), "false_alarms": sum(r["correct"] for r in stepped_in),
            "not_read": sum(r["verdict"] == "not read" for r in rows)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "test"], required=True)
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    runs = {}
    for path in sorted((ROOT / "results").glob("**/run_*.json")):
        run = json.loads(path.read_text())
        # Runs from before the dev/held-out split have no "split" and are skipped.
        # The ML-only and hybrid agents record one model answer, not the readings, so there is nothing to replay.
        if run.get("split") == args.split and run["agent"].startswith(("llm", "baseline")):
            runs[str(path.relative_to(ROOT))] = [replay(r) for r in run["results"]]
    total = summarize([r for rows in runs.values() for r in rows])
    for name, rows in runs.items():
        s = summarize(rows)
        print(f"{name}\n  wrong answers caught {s['wrong_caught']}/{s['wrong']}, false alarms {s['false_alarms']}/{s['right']}"
              f", not read {s['not_read']}")
        for r in rows:
            if r["verdict"] != "pass" or not r["correct"]:
                why = "; ".join(f"{x['service']}/{x['fault']}: {x['detail']}" for x in r["signals"]) or "no signal"
                print(f"    {r['verdict']:<9} {'right' if r['correct'] else 'WRONG'} {r['scenario']:<38} "
                      f"{r['answer']} (truth {r['expected']})  [{why}]")
    print(f"\n{args.split}: {total}")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"split": args.split, "total": total, "runs": runs}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
