"""How much does an agent's score move between runs? Compare several runs of the same agent on the same scenarios.

    python eval/repeat_report.py results/cpufix/run_llm-...-dev_*.json results/repeat/run2/run_*.json ...

Prints each run's score, the mean and range, and every scenario whose pass/fail differed between runs, with
the answers given. Only scenarios present in every run are compared. Writes JSON with --out.
"""
import argparse
import json
import statistics
import sys
from pathlib import Path


def answer(result: dict) -> str:
    g = result["grade"]
    acts = ",".join(g.get("actions") or []) or "no action"
    return f"{g.get('diagnosed')}/{g.get('diagnosed_fault')} {acts}"


def compare(runs: list[dict]) -> dict:
    by_run = [{r["scenario"]: r for r in run["results"]} for run in runs]
    common = sorted(set.intersection(*(set(b) for b in by_run)))
    scores = [sum(b[s]["grade"]["correct"] for s in common) for b in by_run]
    unstable = []
    for s in common:
        outcomes = [b[s]["grade"]["correct"] for b in by_run]
        if len(set(outcomes)) > 1:
            unstable.append({"scenario": s, "passed": outcomes, "answers": [answer(b[s]) for b in by_run]})
    always_fail = [s for s in common if not any(b[s]["grade"]["correct"] for b in by_run)]
    unsafe = [sum(b[s]["grade"].get("unsafe_actions", 0) for s in common) for b in by_run]
    return {
        "n": len(common), "runs": len(runs), "scores": scores,
        "mean": round(statistics.mean(scores), 2), "min": min(scores), "max": max(scores),
        "stdev": round(statistics.stdev(scores), 2) if len(scores) > 1 else 0.0,
        "unsafe_actions": unsafe, "unstable": unstable, "always_fail": always_fail,
        "files": [run.get("_path") for run in runs], "commits": [run.get("commit") for run in runs],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", help="run_*.json files of the same agent and split")
    ap.add_argument("--out", help="write the comparison as JSON here")
    args = ap.parse_args(argv)
    if len(args.runs) < 2:
        print("need at least two runs")
        return 1
    runs = []
    for p in args.runs:
        run = json.loads(Path(p).read_text())
        run["_path"] = p
        runs.append(run)
    if len({(r["agent"], r.get("model"), r.get("split")) for r in runs}) > 1:
        print("warning: these runs are not all the same agent, model and split", file=sys.stderr)
    c = compare(runs)
    for run, score, unsafe in zip(runs, c["scores"], c["unsafe_actions"]):
        print(f"{run['started']}  commit {run.get('commit')}  {score}/{c['n']}  unsafe actions {unsafe}")
    print(f"\nmean {c['mean']}/{c['n']}, range {c['min']}-{c['max']}, stdev {c['stdev']}")
    print(f"pass/fail differed between runs in {len(c['unstable'])}/{c['n']} scenarios; "
          f"failed in every run: {len(c['always_fail'])}")
    for u in c["unstable"]:
        marks = " ".join("P" if p else "F" for p in u["passed"])
        print(f"  {u['scenario']:<40} {marks}   " + " | ".join(u["answers"]))
    for s in c["always_fail"]:
        print(f"  always fails: {s}")
    if args.out:
        Path(args.out).write_text(json.dumps(c, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
