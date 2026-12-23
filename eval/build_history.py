"""Build the past incidents the agent can look up, from one recorded run on the DEV scenarios.

    python eval/build_history.py results/repeat/run3/run_llm-*.json      # writes agent/sre_agent/past_incidents.json
    python eval/build_history.py results/repeat/run3/run_llm-*.json --check results/evidence-gate/run*/run_*.json

Each record is what the agent had read before its first fix, plus the confirmed cause and fix (the scenario's answer,
as a postmortem would record it, not the agent's own diagnosis). Held-out scenarios are refused, so scores on them
stay honest. Scenario names give the answer away, so records are numbered instead.

--check tests the lookup alone, without a model: how often does the most similar past incident have the right fault
type? Dev incidents are looked up with themselves left out.
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "agent")]

from run_eval import load_scenarios  # noqa: E402

from sre_agent.history import HISTORY_FILE, History, findings  # noqa: E402


def causes(expected: dict) -> list[dict]:
    keys = ("root_cause_service", "fault_type", "action")
    return [{k: e[k] for k in keys} for e in [expected, *expected.get("also", [])]]


def build(run: dict, dev: set[str]) -> list[dict]:
    held_out = [r["scenario"] for r in run["results"] if r["scenario"] not in dev]
    if held_out:
        raise SystemExit(f"refused: {len(held_out)} scenarios in this run are not dev scenarios, e.g. {held_out[0]}")
    return [{"id": f"INC-{i:03d}", "alert": r["trace"]["incident"]["alert"], "findings": findings(r["trace"]["steps"]),
             "causes": causes(r["expected"])} for i, r in enumerate(run["results"], 1)]


def hits(cases: list[tuple[History, dict]]) -> dict:
    """Top-1: the best match has the same main fault type. Top-3: one of the three best does."""
    first = any3 = 0
    misses = []
    for history, r in cases:
        want = r["expected"]["fault_type"]
        got = [[c["fault_type"] for c in m["causes"]]
               for m in history.similar(findings(r["trace"]["steps"]))]
        first += bool(got) and want in got[0]
        any3 += any(want in g for g in got)
        if not got or want not in got[0]:
            misses.append(f"{r['scenario']}: {want}, found {got}")
    return {"n": len(cases), "top1": first, "top3": any3, "misses": misses}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--check", nargs="*", metavar="RUN", help="score the lookup on dev and on these other runs")
    args = ap.parse_args()
    run = json.loads(Path(args.run).read_text())
    records = build(run, {s["id"] for s in load_scenarios(None, "dev")})
    if args.check is None:
        HISTORY_FILE.write_text(json.dumps({"source": Path(args.run).name, "incidents": records}, indent=1) + "\n")
        print(f"wrote {len(records)} incidents to {HISTORY_FILE}")
        return 0
    left_out = [(History(records[:i] + records[i + 1:]), r) for i, r in enumerate(run["results"])]
    print("dev, itself left out:", json.dumps(hits(left_out), indent=1))
    for path in args.check:
        cases = [(History(records), r) for r in json.loads(Path(path).read_text())["results"]]
        print(f"{path}:", json.dumps(hits(cases), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
