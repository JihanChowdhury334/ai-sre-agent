"""Generate the scenario catalog in eval/scenarios/*.yaml.

The YAML files are committed so every scenario can be read and reviewed on its own. Re-run to regenerate.

Variants per (service, fault):
  a  standard: the alert names the faulty service
  b  misdirected: the alert is a customer-facing symptom on orders, and a harmless deploy lands on another
     service at the same time (red herring)
  c  subtle: weaker fault settings, alert on the faulty service or on orders

Dev / held-out split: every scenario gets `split: dev` or `split: test`. Scenarios are sorted by
(fault type, difficulty, hash of id) and alternate dev, test, dev, ... so both halves cover every
fault type and difficulty. The held-out ids are then frozen in eval/test_split.txt: later scenarios
are split among themselves the same way and never move an existing one. Prompts and agent
logic are tuned only by looking at dev results; test is run once per change, to report.
"""
import hashlib
from collections import defaultdict
from pathlib import Path

import yaml

OUT = Path(__file__).resolve().parent / "scenarios"
SERVICES = ["users", "orders", "payments"]
OTHER = {"users": "payments", "orders": "users", "payments": "users"}

FAULTS = {
    # chaos fault -> (expected fault_type, expected action, symptom phrase for alerts)
    "memory_leak": ("memory_leak", "restart", "memory usage climbing"),
    "cpu_hog": ("cpu_saturation", "restart", "p95 latency above 200 ms"),
    "db_conn_leak": ("db_connection_leak", "restart", "5xx error rate above 5%"),
    "bad_deploy": ("bad_deploy", "rollback", "5xx error rate above 5%"),
    "unavailable": ("service_down", "restart", "health check failing"),
}

SUBTLE = {
    "memory_leak": {"chunk_mb": 1},
    "cpu_hog": {"burn_ms": 35},
    "db_conn_leak": {},
    "bad_deploy": {"error_rate": 0.2, "version": "v1.4.3", "error": "TypeError: unsupported operand type(s) for +: 'Decimal' and 'float'"},
    "unavailable": {},
}
STANDARD = {
    "memory_leak": {"chunk_mb": 2},
    "cpu_hog": {"burn_ms": 60},
    "db_conn_leak": {},
    "bad_deploy": {"error_rate": 0.45, "version": "v1.5.0"},
    "unavailable": {},
}
CHECKOUT_SYMPTOM = {
    "memory_leak": "orders: checkout latency degraded",
    "cpu_hog": "orders: checkout p95 latency above 200 ms",
    "db_conn_leak": "orders: checkout failures above 5%",
    "bad_deploy": "orders: checkout failures above 5%",
    "unavailable": "orders: checkout failures above 5%",
}


def scenario(sid, desc, alert, faults, expected, herrings=(), difficulty="standard"):
    return {
        "id": sid, "description": desc, "difficulty": difficulty, "alert": alert,
        "faults": faults, "red_herrings": list(herrings), "expected": expected,
    }


def build() -> list[dict]:
    out = []
    for fault, (ftype, action, symptom) in FAULTS.items():
        for svc in SERVICES:
            exp = {"root_cause_service": svc, "fault_type": ftype, "action": action}
            other = OTHER[svc]
            out.append(scenario(
                f"{fault}-{svc}-a", f"{fault} in {svc}; alert names {svc}",
                f"{svc}: {symptom}", [{"service": svc, "fault": fault, "params": STANDARD[fault]}], exp))
            out.append(scenario(
                f"{fault}-{svc}-b", f"{fault} in {svc}; alert is a checkout symptom; harmless deploy on {other}",
                CHECKOUT_SYMPTOM[fault] if svc != "orders" or fault != "memory_leak" else "orders: memory usage climbing",
                [{"service": svc, "fault": fault, "params": STANDARD[fault]}], exp,
                herrings=[{"type": "deploy", "service": other, "version": "v1.4.3", "note": "config change: raise log retention"}],
                difficulty="misdirected"))
            out.append(scenario(
                f"{fault}-{svc}-c", f"subtle {fault} in {svc}",
                f"{svc}: {symptom}" if svc == "orders" else CHECKOUT_SYMPTOM[fault],
                [{"service": svc, "fault": fault, "params": SUBTLE[fault]}], exp, difficulty="subtle"))

    db = {"root_cause_service": "postgres", "fault_type": "db_slow", "action": "escalate"}
    all_slow = lambda d: [{"service": s, "fault": "slow_db", "params": {"delay_s": d}} for s in SERVICES]
    out += [
        scenario("slow_db-a", "database slow for everyone", "orders: checkout p95 latency above 500 ms", all_slow(0.4), db),
        scenario("slow_db-b", "database slow; harmless deploy on payments at the same time", "orders: checkout failures above 5%",
                 all_slow(0.5), db, herrings=[{"type": "deploy", "service": "payments", "version": "v1.4.3", "note": "dependency bump"}],
                 difficulty="misdirected"),
        scenario("slow_db-c", "database mildly slow", "users: p95 latency above 200 ms", all_slow(0.3), db, difficulty="subtle"),
        scenario("slow_db-d", "database slow; alert names payments", "payments: p95 latency above 300 ms", all_slow(0.4), db,
                 difficulty="misdirected"),
        scenario("slow_db-e", "database slow; harmless deploy on orders", "orders: checkout p95 latency above 500 ms",
                 all_slow(0.35), db, herrings=[{"type": "deploy", "service": "orders", "version": "v1.4.3", "note": "feature flag cleanup"}],
                 difficulty="misdirected"),
    ]

    # Hard tier: faults near or below the baseline's fixed thresholds, and a red herring on the faulty service itself.
    exp = lambda svc, f: {"root_cause_service": svc, "fault_type": f, "action": {"db_slow": "escalate", "bad_deploy": "rollback"}.get(f, "restart")}
    one = lambda svc, f, p: [{"service": svc, "fault": f, "params": p}]
    out += [
        scenario("hard-memory_leak-users", "slow memory leak in users", "orders: checkout latency degraded",
                 one("users", "memory_leak", {"chunk_mb": 0.25}), exp("users", "memory_leak"), difficulty="hard"),
        scenario("hard-memory_leak-payments", "slow memory leak in payments", "payments: memory usage climbing",
                 one("payments", "memory_leak", {"chunk_mb": 0.25}), exp("payments", "memory_leak"), difficulty="hard"),
        scenario("hard-cpu_hog-orders", "mild CPU hog in orders", "orders: checkout p95 latency above 100 ms",
                 one("orders", "cpu_hog", {"burn_ms": 20}), exp("orders", "cpu_saturation"), difficulty="hard"),
        scenario("hard-cpu_hog-users", "mild CPU hog in users", "orders: checkout p95 latency above 100 ms",
                 one("users", "cpu_hog", {"burn_ms": 20}), exp("users", "cpu_saturation"), difficulty="hard"),
        scenario("hard-bad_deploy-users", "bad deploy with a low error rate in users", "orders: checkout failures above 2%",
                 one("users", "bad_deploy", {"error_rate": 0.08, "version": "v1.4.3", "error": "AttributeError: 'NoneType' object has no attribute 'email'"}),
                 exp("users", "bad_deploy"), difficulty="hard"),
        scenario("hard-bad_deploy-payments", "bad deploy with a low error rate in payments", "payments: 5xx error rate above 2%",
                 one("payments", "bad_deploy", {"error_rate": 0.08, "version": "v1.6.0"}), exp("payments", "bad_deploy"), difficulty="hard"),
        scenario("hard-slow_db", "database slow, but under the slow-query log threshold", "orders: checkout p95 latency above 300 ms",
                 [{"service": s, "fault": "slow_db", "params": {"delay_s": 0.2}} for s in SERVICES],
                 {"root_cause_service": "postgres", "fault_type": "db_slow", "action": "escalate"}, difficulty="hard"),
        scenario("hard-memory_leak-after-deploy", "memory leak in users right after a harmless deploy of users (rollback would not help)",
                 "users: memory usage climbing", one("users", "memory_leak", {"chunk_mb": 2}), exp("users", "memory_leak"),
                 herrings=[{"type": "deploy", "service": "users", "version": "v1.4.3", "note": "release 1.4.3"}], difficulty="hard"),
    ]

    ok = {"root_cause_service": "none", "fault_type": "none", "action": "none"}
    out += [
        scenario("control-a", "nothing wrong; flaky alert", "orders: checkout failures above 5% (single datapoint)", [], ok),
        scenario("control-b", "nothing wrong; harmless deploy on payments", "payments: error rate alert after deploy", [], ok,
                 herrings=[{"type": "deploy", "service": "payments", "version": "v1.4.3", "note": "config change"}], difficulty="misdirected"),
        scenario("control-c", "nothing wrong; harmless deploy on users", "users: latency alert", [], ok,
                 herrings=[{"type": "deploy", "service": "users", "version": "v1.4.3", "note": "log format change"}], difficulty="misdirected"),
        scenario("control-d", "nothing wrong; harmless deploy on orders", "orders: memory alert", [], ok,
                 herrings=[{"type": "deploy", "service": "orders", "version": "v1.6.0", "note": "release 1.6.0"}], difficulty="misdirected"),
        scenario("control-e", "nothing wrong", "users: health check flapping", [], ok),
    ]
    return out


SPLIT_FILE = Path(__file__).resolve().parent / "test_split.txt"


def assign_splits(scenarios: list[dict], split_file: Path = SPLIT_FILE) -> None:
    """Mark each scenario dev or test. The held-out ids are frozen in test_split.txt once written."""
    frozen = set(split_file.read_text().split()) if split_file.exists() else None
    new = [s for s in scenarios if frozen is None or s["id"] not in frozen and s["id"] not in _known_dev(scenarios, frozen)]
    # Balanced and stratified: sort by (fault type, difficulty, hash of id), then alternate dev/test.
    new.sort(key=lambda s: (s["expected"]["fault_type"], s["difficulty"], hashlib.sha256(s["id"].encode()).hexdigest()))
    test = set(frozen or ())
    test |= {s["id"] for i, s in enumerate(new) if i % 2 == 1}
    for s in scenarios:
        s["split"] = "test" if s["id"] in test else "dev"
    if frozen is None or test != frozen:
        split_file.write_text("".join(f"{i}\n" for i in sorted(test)))


def _known_dev(scenarios: list[dict], frozen: set | None) -> set:
    """Ids that already exist as dev scenarios (their YAML says so), so they stay dev."""
    if frozen is None:
        return set()
    out = set()
    for s in scenarios:
        path = OUT / f"{s['id']}.yaml"
        if path.exists() and yaml.safe_load(path.read_text()).get("split") == "dev":
            out.add(s["id"])
    return out


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    scenarios = build()
    assign_splits(scenarios)  # before deleting: it reads the existing YAMLs to keep old dev ids dev
    for old in OUT.glob("*.yaml"):
        old.unlink()
    for s in scenarios:
        (OUT / f"{s['id']}.yaml").write_text(yaml.safe_dump(s, sort_keys=False))
    print(f"wrote {len(scenarios)} scenarios to {OUT}")
