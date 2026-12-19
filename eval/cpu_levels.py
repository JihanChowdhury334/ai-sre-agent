"""Measure each service's CPU (the CPUSaturated alert's own expression) during scenarios, to set its threshold.

    docker compose up -d
    python eval/cpu_levels.py --split dev --only "control-*,*cpu*"

For each scenario: clean restart, steady load, inject the faults, then sample
rate(process_cpu_seconds_total[30s]) per service from Prometheus for --watch seconds and keep the peak.
Prints, per scenario, the peak of every service, marking the services that run a CPU hog. Tune on dev only.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check_alerts import PROM, wait_quiet  # noqa: E402
from loadgen import LoadGen  # noqa: E402
from run_eval import load_scenarios, reset_all  # noqa: E402
from stack import SERVICES, admin  # noqa: E402

EXPR = "rate(process_cpu_seconds_total[30s])"


def cpu_now() -> dict[str, float]:
    r = httpx.get(f"{PROM}/api/v1/query", params={"query": EXPR}, timeout=5).json()["data"]["result"]
    return {x["metric"]["job"]: float(x["value"][1]) for x in r if x["metric"].get("job") in SERVICES}


def run_one(sc: dict, watch: float) -> dict:
    reset_all()
    wait_quiet()
    time.sleep(35)  # let the 30 s rate window forget the restart itself
    for h in sc["red_herrings"]:
        admin(h["service"], "POST", "/admin/deploy", {"version": h["version"], "note": h["note"]})
    for f in sc["faults"]:
        admin(f["service"], "POST", "/admin/chaos", {"fault": f["fault"], "params": f.get("params") or {}})
    peak = {s: 0.0 for s in SERVICES}
    end = time.time() + watch
    while time.time() < end:
        for s, v in cpu_now().items():
            peak[s] = max(peak[s], v)
        time.sleep(2)
    hogged = sorted({f["service"] for f in sc["faults"] if f["fault"] == "cpu_hog"})
    return {"id": sc["id"], "split": sc.get("split"), "hogged": hogged, "peak_cores": {s: round(v, 3) for s, v in peak.items()}}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated id globs")
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--rps", type=float, default=20)
    ap.add_argument("--watch", type=float, default=60, help="seconds to sample after injecting")
    ap.add_argument("--out", help="write the results as JSON here")
    args = ap.parse_args()
    results = []
    with LoadGen(args.rps):
        for sc in load_scenarios(args.only, args.split):
            r = run_one(sc, args.watch)
            results.append(r)
            cells = "  ".join(f"{s}={v:.3f}{'*' if s in r['hogged'] else ''}" for s, v in r["peak_cores"].items())
            print(f"{r['id']:<40} {cells}", flush=True)
    reset_all()
    healthy = [v for r in results for s, v in r["peak_cores"].items() if s not in r["hogged"]]
    hogs = [v for r in results for s, v in r["peak_cores"].items() if s in r["hogged"]]
    if healthy:
        print(f"\nservices without a CPU hog: peak {max(healthy):.3f} cores (n={len(healthy)})")
    if hogs:
        print(f"services with a CPU hog:    lowest peak {min(hogs):.3f} cores (n={len(hogs)})   (* = hogged)")
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
