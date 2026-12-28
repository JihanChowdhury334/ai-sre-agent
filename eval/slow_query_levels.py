"""Measure what the evidence gate reads during database faults: slow-query lines and full DB pools, per service.

    docker compose up -d postgres users orders payments prometheus
    python eval/slow_query_levels.py --split dev --only "control-*,*slow*,*conn_leak*,*connleak*"

For each scenario: clean restart, steady load, inject the faults the way run_eval.py does, then every few seconds
read every service exactly as the gate does (Toolbox.observe: health, metrics, logs since the incident started).
It keeps, per service, the most slow-query lines seen and whether the pool was ever full, and prints the signals
the gate gave at the end (deploys are not read, so bad_deploy never shows there). The chaos state is used only to mark which services carry which fault. Tune on dev only.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "agent"))
from loadgen import LoadGen  # noqa: E402
from run_eval import load_scenarios, reset_all  # noqa: E402
from stack import SERVICES, admin  # noqa: E402

from sre_agent import evidence, telemetry  # noqa: E402
from sre_agent.config import AgentConfig  # noqa: E402


def read(cfg: AgentConfig, metrics, since: float) -> dict[str, evidence.Reading]:
    readings = evidence.empty()
    for s, r in readings.items():
        r.health = telemetry.health(cfg, s)
        r.metrics = metrics.summary(s)
        r.slow_queries = evidence.slow_query_lines(telemetry.read_logs(cfg.log_dir, s, since) or {})
    return readings


def pool_full(r: evidence.Reading) -> bool:
    pool = (r.metrics or {}).get("db_pool") or {}
    return bool(pool.get("max")) and (pool.get("in_use", 0) >= pool["max"] or pool.get("waiting", 0) > 0)


def run_one(sc: dict, cfg: AgentConfig, metrics, settle: float, develop: float, watch: float) -> dict:
    reset_all()
    time.sleep(settle)
    start = time.time()
    for h in sc.get("red_herrings", []):
        if h["type"] == "deploy":
            admin(h["service"], "POST", "/admin/deploy", {"version": h["version"], "note": h["note"]})
    for f in sc["faults"]:
        admin(f["service"], "POST", "/admin/chaos", {"fault": f["fault"], "params": f.get("params") or {}})
    time.sleep(sc.get("develop_s", develop))
    most = {s: 0 for s in SERVICES}
    full = {s: False for s in SERVICES}
    end = time.time() + watch
    readings = {}
    while True:
        readings = read(cfg, metrics, start)
        for s, r in readings.items():
            most[s] = max(most[s], r.slow_queries)
            full[s] = full[s] or pool_full(r)
        if time.time() >= end:
            break
        time.sleep(3)
    faults = {s: sorted(f["fault"] for f in sc["faults"] if f["service"] == s) for s in SERVICES}
    return {"id": sc["id"], "faults": faults, "slow_query_lines": most, "pool_full": full,
            "signals": [x.to_dict() for x in evidence.signals(readings, cfg.rss_limit_mb)]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated id globs")
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--rps", type=float, default=20)
    ap.add_argument("--settle", type=float, default=4)
    ap.add_argument("--develop", type=float, default=12, help="seconds after injecting before the first reading (as run_eval.py)")
    ap.add_argument("--watch", type=float, default=60, help="seconds to keep reading after that")
    ap.add_argument("--out", help="write the results as JSON here")
    args = ap.parse_args()
    cfg = AgentConfig()
    metrics = telemetry.make_metrics(cfg)
    results = []
    with LoadGen(args.rps):
        for sc in load_scenarios(args.only, args.split):
            r = run_one(sc, cfg, metrics, args.settle, args.develop, args.watch)
            results.append(r)
            cells = "  ".join(f"{s}={r['slow_query_lines'][s]}{'F' if r['pool_full'][s] else ''}"
                              f"{'[' + ','.join(r['faults'][s]) + ']' if r['faults'][s] else ''}" for s in SERVICES)
            print(f"{r['id']:<40} {cells}   gate: {evidence.describe([evidence.Signal(**x) for x in r['signals']])}",
                  flush=True)
    reset_all()
    print("\nslow-query lines = most seen in the service's logs since the incident started; F = its pool was full")
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
