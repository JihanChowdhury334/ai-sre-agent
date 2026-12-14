"""Check that the Prometheus alert rules catch each injected fault, and stay quiet when nothing is wrong.

Needs the Docker Compose stack (services + Prometheus with deploy/prometheus/alerts.yml):
    docker compose up -d
    python eval/check_alerts.py                    # every scenario
    python eval/check_alerts.py --only "*-a,control-*"

For each scenario it waits until no alert is firing, injects the fault under steady load, and polls
Prometheus until the alert that matches the fault fires on the right service (or a timeout passes).
Controls pass if no alert fires during the same window. Results go to results/alerts_<time>.json.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from loadgen import LoadGen  # noqa: E402
from run_eval import load_scenarios, reset_all  # noqa: E402
from stack import admin  # noqa: E402

PROM = "http://localhost:9090"
# fault type -> alerts that count as "detected" (on the faulty service; DatabaseSlow is stack-wide)
EXPECTED_ALERTS = {
    "memory_leak": {"MemoryHigh"},
    "cpu_saturation": {"CPUSaturated", "HighLatency"},
    "db_connection_leak": {"DBPoolExhausted"},
    "bad_deploy": {"HighErrorRate"},
    "service_down": {"ServiceDown"},
    "db_slow": {"DatabaseSlow"},
}


def firing() -> list[dict]:
    alerts = httpx.get(f"{PROM}/api/v1/alerts", timeout=5).json()["data"]["alerts"]
    return [a for a in alerts if a["state"] == "firing"]


def wait_quiet(timeout: float = 120) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not firing():
            return True
        time.sleep(3)
    return False


def matches(alert: dict, ftype: str, service: str) -> bool:
    if alert["labels"]["alertname"] not in EXPECTED_ALERTS.get(ftype, set()):
        return False
    return ftype == "db_slow" or alert["labels"].get("job") == service


def causes(sc: dict) -> list[dict]:
    """Every independent root cause the alerts should catch: the main one plus any listed under 'also'."""
    exp = sc["expected"]
    return [exp, *exp.get("also", [])]


def newly_detected(alerts: list[dict], pending: list[dict]) -> list[dict]:
    """The pending causes that one of these firing alerts matches."""
    return [c for c in pending
            if any(matches(a, c["fault_type"], c["root_cause_service"]) for a in alerts)]


def run_one(sc: dict, timeout: float) -> dict:
    exp = sc["expected"]
    reset_all()
    quiet = wait_quiet()
    for h in sc["red_herrings"]:
        admin(h["service"], "POST", "/admin/deploy", {"version": h["version"], "note": h["note"]})
    for f in sc["faults"]:
        admin(f["service"], "POST", "/admin/chaos", {"fault": f["fault"], "params": f.get("params") or {}})
    start = time.time()
    seen: set[str] = set()
    pending = [c for c in causes(sc) if c["fault_type"] != "none"]
    per_cause: dict[str, float | None] = {f'{c["root_cause_service"]}/{c["fault_type"]}': None for c in pending}
    # Faults: watch until every cause is caught. Controls (no causes): watch the whole window for false alarms.
    while time.time() - start < timeout and (pending or not per_cause):
        alerts = firing()
        seen |= {f'{a["labels"]["alertname"]}:{a["labels"].get("job", "-")}' for a in alerts}
        for c in newly_detected(alerts, pending):
            per_cause[f'{c["root_cause_service"]}/{c["fault_type"]}'] = round(time.time() - start, 1)
            pending.remove(c)
        time.sleep(2)
    if exp["fault_type"] == "none":
        ok, detected_after = not seen, None
    else:
        # A scenario with two independent faults passes only if both were caught.
        ok = all(t is not None for t in per_cause.values())
        detected_after = max(per_cause.values()) if ok else None
    return {"id": sc["id"], "split": sc.get("split"), "difficulty": sc["difficulty"], "fault_type": exp["fault_type"],
            "service": exp["root_cause_service"], "ok": ok, "detected_after_s": detected_after,
            "detected_per_cause": per_cause, "alerts_seen": sorted(seen), "started_quiet": quiet}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated id globs")
    ap.add_argument("--rps", type=float, default=20)
    ap.add_argument("--timeout", type=float, default=75, help="seconds to wait for the alert")
    args = ap.parse_args()
    scenarios = load_scenarios(args.only)
    out = HERE.parent / "results" / f"alerts_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    results = []
    with LoadGen(args.rps):
        for i, sc in enumerate(scenarios, 1):
            r = run_one(sc, args.timeout)
            results.append(r)
            out.write_text(json.dumps(results, indent=1))
            print(f"[{i:>2}/{len(scenarios)}] {'PASS' if r['ok'] else 'MISS'} {r['id']:<30} "
                  f"after={r['detected_after_s']} seen={r['alerts_seen']}", flush=True)
    reset_all()
    faults = [r for r in results if r["fault_type"] != "none"]
    controls = [r for r in results if r["fault_type"] == "none"]
    times = [r["detected_after_s"] for r in faults if r["ok"]]
    print(f"\nfaults detected by the matching alert: {sum(r['ok'] for r in faults)}/{len(faults)}"
          + (f", median {statistics.median(times)} s, max {max(times)} s" if times else ""))
    for tier in sorted({r["difficulty"] for r in faults}):
        t = [r for r in faults if r["difficulty"] == tier]
        print(f"  {tier:<12} {sum(r['ok'] for r in t)}/{len(t)}")
    print(f"controls with no alert: {sum(r['ok'] for r in controls)}/{len(controls)}")
    print(f"saved {out}")


if __name__ == "__main__":
    main()
