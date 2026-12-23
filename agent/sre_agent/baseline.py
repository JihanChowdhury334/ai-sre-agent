"""Rule-based baseline agent. Same tools, same trace, no LLM.

It encodes a fixed runbook with hand-set thresholds, so evals run without an API key and the LLM agent has
something honest to beat.
"""
from __future__ import annotations

import time

from .config import DEPENDENCIES, SERVICES, AgentConfig
from .tools import ACTION_FOR_FAULT, Approver, Incident, Toolbox, Trace, auto_approve

RSS_MB = 300
GROWTH_MB_PER_MIN = 60
CPU_CORES = 0.5
ERROR_RATE = 0.05
SLOW_P95_MS = 300


def _log_text(logs: dict) -> str:
    return " ".join(f"{g['msg']} {g['example']}" for g in logs.get("groups", []))


def _count(logs: dict, needle: str) -> int:
    return sum(g["count"] for g in logs.get("groups", []) if needle in f"{g['msg']} {g['example']}")


def run_baseline(incident: Incident, cfg: AgentConfig | None = None, approver: Approver = auto_approve, metrics=None) -> Trace:
    cfg = cfg or AgentConfig()
    trace = Trace(incident, agent="baseline")
    t = Toolbox(cfg, incident, trace, approver, metrics)
    t.require_remediation = False  # a fixed runbook gives the same answer when asked again

    services = t.call("list_services", {})
    metrics_by = {s: t.call("get_service_metrics", {"service": s}) for s in SERVICES}
    logs = {s: t.call("get_error_logs", {"service": s}) for s in SERVICES}
    deploys = t.call("get_recent_deploys", {})

    root, fault, why = "none", "none", "all signals within normal ranges"

    down = [s for s in SERVICES if services[s]["status"] != "up" or "metrics_scrape" in metrics_by[s]]
    slow_db = [s for s in SERVICES if _count(logs[s], "slow query") >= 3]
    if down:
        # If several are down, blame the one the others depend on.
        down.sort(key=lambda s: -sum(s in DEPENDENCIES[o] for o in down))
        root, fault, why = down[0], "service_down", f"{down[0]} fails health checks / metrics scrapes"
    elif len(slow_db) >= 2:
        root, fault, why = "postgres", "db_slow", f"slow queries logged by {', '.join(slow_db)}"
    else:
        candidates = []  # (score, service, fault, why)
        for s in SERVICES:
            m, lg = metrics_by[s], logs[s]
            pool = m["db_pool"]
            if pool["max"] and pool["in_use"] >= pool["max"] and (pool["waiting"] > 0 or _count(lg, "PoolTimeout") or _count(lg, "Connection is not available")):
                candidates.append((5, s, "db_connection_leak", f"pool {pool['in_use']}/{pool['max']} in use, timeouts"))
            if m["memory_rss_mb"] > RSS_MB or m["memory_growth_mb_per_min"] > GROWTH_MB_PER_MIN:
                candidates.append((4, s, "memory_leak", f"RSS {m['memory_rss_mb']} MB (+{m['memory_growth_mb_per_min']}/min)"))
            if m["cpu_cores_used"] > CPU_CORES:
                candidates.append((3, s, "cpu_saturation", f"CPU {m['cpu_cores_used']} cores, p95 {m['latency_p95_ms']} ms"))
            own_errors = _count(lg, "unhandled exception")
            new_deploys = deploys.get(s, {}).get("deploys_in_window", [])
            if (m["error_rate_5xx"] > ERROR_RATE or own_errors) and new_deploys and own_errors:
                candidates.append((4, s, "bad_deploy", f"{own_errors} unhandled exceptions after deploy {new_deploys[-1]['version']}"))
        if candidates:
            candidates.sort(key=lambda c: -c[0])
            _, root, fault, why = candidates[0]
        elif any(m.get("latency_p95_ms") and m["latency_p95_ms"] > SLOW_P95_MS for m in metrics_by.values()):
            root, fault, why = "postgres", "db_slow", "latency high everywhere with no service-local cause"

    action = ACTION_FOR_FAULT[fault]
    if action != "none":
        t.call("propose_remediation", {"service": root, "action": action, "reason": why})
    t.call("submit_diagnosis", {"root_cause_service": root, "fault_type": fault, "summary": why,
                                "confidence": 0.6 if fault != "none" else 0.5})
    trace.finished = time.time()
    return trace
