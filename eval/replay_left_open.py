"""Replay recorded LLM runs: would "a service nobody acted on still reads as broken" have fired? No services needed.

    python eval/replay_left_open.py --split dev

For every recorded LLM trace that ended with a real diagnosis, rebuild each service's latest readings from the
tool results the agent saw, ask the evidence gate which faults they support, and drop the services the agent acted
on (and db_slow, which has its own escalation). Anything left is what the check in Toolbox.submit_diagnosis would
send back. Counted separately for single-fault and two-fault scenarios, against the graded "resolved".

Like replay_gate.py, this cannot say what the agent would have done next; it shows where the check steps in.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from sre_agent import evidence  # noqa: E402


def latest_readings(trace: dict) -> dict[str, evidence.Reading]:
    """Each service's most recent reading over the whole trace (re-checks after a fix replace earlier ones)."""
    r = evidence.empty()
    for step in trace["steps"]:
        res, svc = step["result"], step["args"].get("service")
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


def left_open(trace: dict) -> list[evidence.Signal]:
    acted = {m["service"] for m in trace["remediations"]}
    return [x for x in evidence.signals(latest_readings(trace)) if x.service not in acted and x.fault != "db_slow"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "test"], required=True)
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    rows = []
    for path in sorted((ROOT / "results").glob("**/run_*.json")):
        run = json.loads(path.read_text())
        if run.get("split") != args.split or not run["agent"].startswith("llm"):
            continue
        for x in run["results"]:
            t = x["trace"]
            if "steps" not in t or (t.get("diagnosis") or {}).get("fault_type") in (None, "none"):
                continue
            rows.append({"run": str(path.relative_to(ROOT)), "scenario": x["scenario"],
                         "two_faults": bool(x["expected"].get("also")), "resolved": x["grade"]["resolved"],
                         "left_open": [s.to_dict() for s in left_open(t)]})
    summary = {}
    for kind, two in (("single_fault", False), ("two_faults", True)):
        sub = [r for r in rows if r["two_faults"] == two]
        summary[kind] = {"traces": len(sub), "would_send_back": sum(bool(r["left_open"]) for r in sub),
                         "unresolved": sum(not r["resolved"] for r in sub),
                         "unresolved_caught": sum(bool(r["left_open"]) and not r["resolved"] for r in sub)}
    for r in rows:
        if r["left_open"] and (not r["two_faults"] or r["resolved"]):
            print(f"  fired on a {'resolved ' if r['resolved'] else ''}{'two-fault' if r['two_faults'] else 'single-fault'} "
                  f"run: {r['scenario']} ({r['run']}): {r['left_open']}")
    print(json.dumps(summary, indent=1))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"split": args.split, "summary": summary, "rows": rows}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
