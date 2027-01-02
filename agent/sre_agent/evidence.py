"""The evidence gate: what the telemetry itself says is wrong, worked out without any model.

An LLM can talk itself out of a real fault, a classifier can be confidently wrong about a fault it never saw,
and a log line can carry text written by an attacker. So no agent's word is enough on its own:

    propose_remediation   a restart or rollback is refused unless a reading of THAT service supports it
    submit_diagnosis      "nothing is wrong" is sent back once while a reading is out of range
    hybrid router         a confident ML answer is used only if a reading supports the same fault

This module turns readings into signals and never decides what to do. Escalating to a human is always allowed.

What an attacker can influence: log text. So the signals that unlock a restart or rollback use only health
checks, metrics and the deploy record. db_slow is read from logs, but it can only lead to an escalation or hold back
a restart, never cause one.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .config import SERVICES

# Same limit as the CPUSaturated alert (deploy/prometheus/alerts.yml), chosen from dev data: healthy services
# peaked at 0.08 cores and the weakest CPU hog at 0.27.
CPU_CORES = 0.15
RSS_MB = 150                # this and the growth limit are the ones the get_service_metrics description gives the LLM
GROWTH_MB_PER_MIN = 25
ERROR_RATE = 0.02
SLOW_QUERY_LINES = 3        # per service; two services are needed before the database is blamed
# DB query p95 (time once a connection is checked out). Dev, all 38 scenarios (eval/slow_query_levels.py,
# results/querylat/): no slow database 92 ms at most (a CPU hog slows its own queries), connection leaks no reading
# at all (no query finishes), slow databases 488 ms or more. 200 sits between them with room on both sides.
DB_QUERY_MS = 200

FIXED_BY = {"restart": {"memory_leak", "cpu_saturation", "db_connection_leak", "service_down"},
            "rollback": {"bad_deploy"}}


@dataclass(frozen=True)
class Signal:
    service: str
    fault: str
    detail: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Reading:
    """Everything known about one service. None means it could not be read, which is never evidence of a fault."""
    health: dict | None = None
    metrics: dict | None = None
    deploys: list | None = None      # deploys inside the alert window
    slow_queries: int = 0


def signals(readings: dict[str, Reading], rss_limit_mb: float = RSS_MB) -> list[Signal]:
    """Every fault the readings support. rss_limit_mb is higher for the Java orders service (a JVM idles at more)."""
    out: list[Signal] = []
    slow = [s for s, r in readings.items() if r.slow_queries >= SLOW_QUERY_LINES]
    if len(slow) >= 2:
        out.append(Signal("postgres", "db_slow", f"slow queries logged by {', '.join(sorted(slow))}"))
    for s, r in readings.items():
        out += _service_signals(s, r, len(slow) >= 2, rss_limit_mb)
    return out


def _service_signals(s: str, r: Reading, database_slow: bool, rss_limit_mb: float) -> list[Signal]:
    m = r.metrics or {}
    health = (r.health or {}).get("status", "up")
    if health != "up" or "metrics_scrape" in m:
        return [Signal(s, "service_down", f"health check: {health}" if health != "up" else "metrics scrape failed")]
    out = []
    rss, growth = m.get("memory_rss_mb") or 0, m.get("memory_growth_mb_per_min") or 0
    pool = m.get("db_pool") or {}
    # A request only waits when every connection is taken.
    pool_full = bool(pool.get("max")) and (pool.get("in_use", 0) >= pool["max"] or pool.get("waiting", 0) > 0)
    # Requests waiting for a connection hold memory, so slow growth means nothing while they queue.
    if rss > rss_limit_mb or (growth > GROWTH_MB_PER_MIN and not pool_full):
        out.append(Signal(s, "memory_leak", f"RSS {rss} MB, growing {growth} MB/min"))
    cpu = m.get("cpu_cores_used") or 0
    if cpu > CPU_CORES:
        out.append(Signal(s, "cpu_saturation", f"{cpu} CPU cores in use, normal is under 0.1"))
    # When every query is slow the pools fill up too. That is the database, not a leak. A leak holds connections
    # without slowing the queries that do run (dev: 0 slow-query lines in every leak, hundreds per service when the
    # database is slow; eval/slow_query_levels.py), so slow queries in this service alone also rule a leak out.
    # The latency metric also covers a database that is slow but not slow enough to log each query.
    own_queries_slow = r.slow_queries >= SLOW_QUERY_LINES or (m.get("db_query_p95_ms") or 0) > DB_QUERY_MS
    if pool_full and not database_slow and not own_queries_slow:
        out.append(Signal(s, "db_connection_leak", f"DB pool {pool['in_use']}/{pool['max']} in use, "
                                                   f"{pool.get('waiting', 0)} waiting"))
    errors = m.get("error_rate_5xx") or 0
    passed_on = any((d.get("error_rate") or 0) > ERROR_RATE for d in (m.get("downstream_calls") or {}).values())
    if r.deploys and errors > ERROR_RATE and not pool_full and not passed_on:
        out.append(Signal(s, "bad_deploy", f"{errors:.0%} of requests fail since {r.deploys[-1].get('version')} shipped, "
                                           "with no full pool or failing dependency to explain it"))
    return out


def supports_action(found: list[Signal], service: str, action: str) -> bool:
    if action not in FIXED_BY:
        return True  # escalate: paging a human needs no proof
    return any(x.service == service and x.fault in FIXED_BY[action] for x in found)


def supports_diagnosis(found: list[Signal], service: str, fault: str) -> bool:
    if fault == "none":
        return not found
    return any(x.service == service and x.fault == fault for x in found)


def slow_query_lines(logs: dict) -> int:
    return sum(g["count"] for g in logs.get("groups", []) if g["msg"] == "slow query")


def describe(found: list[Signal]) -> str:
    return "; ".join(f"{x.service}: {x.detail} ({x.fault})" for x in found) or "every reading is within normal range"


def empty() -> dict[str, Reading]:
    return {s: Reading() for s in SERVICES}
