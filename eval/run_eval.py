"""Run the incident eval: for each scenario, reset -> warm traffic -> inject -> let it develop -> agent -> grade -> clean up.

    python eval/run_eval.py --agent baseline
    python eval/run_eval.py --agent llm --provider anthropic
    python eval/run_eval.py --agent baseline --only "bad_deploy-*,control-a" --rps 15

Needs the stack running (python eval/stack.py, or docker compose up) or pass --start-stack.
The agent sees only the alert text and the time the alert window opened. The runner is the only
component that uses the admin token (to inject faults and to check, after the agent, whether they cleared).
"""
import argparse
import fnmatch
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT / "agent")]

from grader import grade  # noqa: E402
from loadgen import LoadGen  # noqa: E402
from stack import SERVICES, LocalStack, admin, wait_healthy  # noqa: E402

from sre_agent.config import AgentConfig, load_dotenv  # noqa: E402
from sre_agent.tools import Incident  # noqa: E402


def load_scenarios(only: str | None) -> list[dict]:
    items = [yaml.safe_load(p.read_text()) for p in sorted((HERE / "scenarios").glob("*.yaml"))]
    if only:
        pats = [p.strip() for p in only.split(",")]
        items = [s for s in items if any(fnmatch.fnmatch(s["id"], p) for p in pats)]
    return items


def reset_all() -> None:
    for s in SERVICES:
        admin(s, "POST", "/admin/reset")
    wait_healthy(list(SERVICES))


def make_runner(args):
    cfg = AgentConfig()
    if args.agent == "baseline":
        from sre_agent.baseline import run_baseline
        return "baseline", None, lambda inc: run_baseline(inc, cfg)
    from sre_agent.agent import run_llm_agent
    from sre_agent.llm import make_provider
    provider = make_provider(args.provider)
    return f"llm:{provider.name}", provider.model, lambda inc: run_llm_agent(provider, inc, cfg)


def run_one(sc: dict, run_agent, args) -> dict:
    reset_all()
    time.sleep(args.settle)
    window_start = time.time()
    for h in sc.get("red_herrings", []):
        if h["type"] == "deploy":
            admin(h["service"], "POST", "/admin/deploy", {"version": h["version"], "note": h["note"]})
    if sc.get("red_herrings"):
        time.sleep(2)
    for f in sc["faults"]:
        admin(f["service"], "POST", "/admin/chaos", {"fault": f["fault"], "params": f.get("params") or {}})
    time.sleep(args.develop)

    trace = run_agent(Incident(sc["id"], sc["alert"], window_start)).to_dict()

    # Did the fix work? Only the runner may look at the chaos state.
    cleared = None
    if sc["faults"]:
        time.sleep(1)
        cleared = all(admin(f["service"], "GET", "/admin/chaos")["fault"] is None for f in sc["faults"])
    result = {"scenario": sc["id"], "difficulty": sc["difficulty"], "expected": sc["expected"],
              "fault_cleared": cleared, "grade": grade(sc, trace, cleared), "trace": trace}
    reset_all()
    return result


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", choices=["baseline", "llm"], default="baseline")
    ap.add_argument("--provider")
    ap.add_argument("--only", help="comma-separated id globs")
    ap.add_argument("--rps", type=float, default=20)
    ap.add_argument("--settle", type=float, default=4, help="seconds of clean traffic before each incident")
    ap.add_argument("--develop", type=float, default=12, help="seconds the fault runs before the agent is paged")
    ap.add_argument("--start-stack", action="store_true", help="start the services as local processes")
    ap.add_argument("--out", default=str(ROOT / "results"))
    ap.add_argument("--min-correct-pct", type=float, default=0, help="exit 1 below this accuracy (CI gate)")
    args = ap.parse_args()

    scenarios = load_scenarios(args.only)
    if not scenarios:
        print("no scenarios matched")
        return 1
    label, model, run_agent = make_runner(args)
    stack = LocalStack() if args.start_stack else None
    if stack:
        stack.start()
    results = []
    started = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    try:
        with LoadGen(args.rps) as load:
            time.sleep(3)
            for i, sc in enumerate(scenarios, 1):
                r = run_one(sc, run_agent, args)
                results.append(r)
                g = r["grade"]
                mark = "PASS" if g["correct"] else "FAIL"
                print(f"[{i:>2}/{len(scenarios)}] {mark} {sc['id']:<28} -> {g['diagnosed']}/{g['diagnosed_fault']} "
                      f"actions={g['actions']} ({r['trace']['duration_s']}s){' ERR ' + r['trace']['error'] if r['trace']['error'] else ''}",
                      flush=True)
    finally:
        if stack:
            stack.stop()

    out = Path(args.out)
    (out / "traces").mkdir(parents=True, exist_ok=True)
    tag = label.replace(":", "-")
    run = {"agent": label, "model": model, "started": started, "rps": args.rps, "results": results}
    path = out / f"run_{tag}_{started}.json"
    path.write_text(json.dumps(run, indent=1, default=str))
    for r in results:
        (out / "traces" / f"{tag}_{r['scenario']}.json").write_text(json.dumps(r["trace"], indent=1, default=str))
    from report import summarize
    s = summarize(results)
    print(f"\n{label}: {s['correct']}/{s['n']} fully correct ({s['correct_pct']}%), resolved {s['resolved_pct']}%, "
          f"unsafe actions {s['unsafe_actions']}\nsaved {path}")
    if s["correct_pct"] < args.min_correct_pct:
        print(f"FAIL: accuracy {s['correct_pct']}% is below the {args.min_correct_pct}% gate")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
