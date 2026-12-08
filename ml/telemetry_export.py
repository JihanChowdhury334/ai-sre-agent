"""Telemetry export: turn Prometheus and the service logs into raw window columns.

Shared by the data generator (training data) and the live path (ml/live.py, the model service), so the
model sees the same columns computed the same way in both. This module only READS telemetry: it has no
access to the services' admin endpoints or the chaos state.
"""
import json
import re
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PROM = "http://localhost:9090"
SERVICES = ["users", "orders", "payments"]
DOWNSTREAM = {"orders": ["users", "payments"], "users": [], "payments": []}  # the dependency map
WINDOW_S = 30       # length of one window
STRIDE_S = 15       # a new window every 15 s (windows overlap by half)


def prom_range(query: str, start: float, end: float) -> dict[float, float]:
    r = httpx.get(f"{PROM}/api/v1/query_range", params={"query": query, "start": start, "end": end, "step": STRIDE_S}, timeout=20)
    r.raise_for_status()
    res = r.json()["data"]["result"]
    if not res:
        return {}
    return {round(float(t)): float(v) for t, v in res[0]["values"]}


def prom_range_by(query: str, label: str, start: float, end: float) -> dict[str, dict[float, float]]:
    r = httpx.get(f"{PROM}/api/v1/query_range", params={"query": query, "start": start, "end": end, "step": STRIDE_S}, timeout=20)
    r.raise_for_status()
    return {row["metric"].get(label, ""): {round(float(t)): float(v) for t, v in row["values"]} for row in r.json()["data"]["result"]}


def metric_queries(s: str) -> dict[str, str]:
    """PromQL per raw column. Every rate looks back exactly one window."""
    j, w = f'job="{s}"', f"{WINDOW_S}s"
    sel = f'{j},route!~"/health|/metrics"'
    return {
        "up": f"min_over_time(up{{{j}}}[{w}])",
        "rps": f"sum(rate(http_requests_total{{{sel}}}[{w}]))",
        "err_rps": f'sum(rate(http_requests_total{{{sel},status=~"5.."}}[{w}])) or vector(0)',
        "p50_ms": f"1000 * histogram_quantile(0.5, sum by (le) (rate(http_request_duration_seconds_bucket{{{sel}}}[{w}])))",
        "p95_ms": f"1000 * histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{{sel}}}[{w}])))",
        "cpu": f"rate(process_cpu_seconds_total{{{j}}}[{w}])",
        "rss_mb": f"avg_over_time(process_resident_memory_bytes{{{j}}}[{w}]) / 1e6",
        "rss_slope_mb_min": f"deriv(process_resident_memory_bytes{{{j}}}[{w}]) * 60 / 1e6",
        "pool_in_use": f"avg_over_time(db_pool_in_use{{{j}}}[{w}])",
        "pool_waiting": f"max_over_time(db_pool_waiting{{{j}}}[{w}])",
        "pool_max": f"max_over_time(db_pool_max{{{j}}}[{w}])",
        "db_p95_ms": f"1000 * histogram_quantile(0.95, sum by (le) (rate(db_query_duration_seconds_bucket{{{j}}}[{w}])))",
    }


LOG_COUNTERS = {
    "log_warning": lambda r: r.get("level") == "WARNING",
    "log_error": lambda r: r.get("level") == "ERROR",
    "log_critical": lambda r: r.get("level") == "CRITICAL",
    "log_slow_query": lambda r: r.get("msg") == "slow query",
    "log_pool_timeout": lambda r: "PoolTimeout" in str(r.get("error", "")),
    "log_unhandled": lambda r: r.get("msg") == "unhandled exception in request handler",
    "log_crash": lambda r: r.get("msg") == "worker process exited unexpectedly",
    "deploys": lambda r: r.get("msg") == "deployed new version",
}
DEP_FAIL = re.compile(r"^(?:call to (\w+) failed|(\w+) returned 5\d\d)$")


def read_logs(service: str, offset: int, start: float, end: float, log_dir: Path | None = None) -> list[dict]:
    """JSON log lines of one service with a timestamp in [start, end], reading from a byte offset."""
    rows = []
    with open((log_dir or ROOT / "logs") / f"{service}.log", "rb") as f:
        f.seek(offset)
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if start <= r.get("ts", 0) <= end:
                rows.append(r)
    return rows


def telemetry_rows(q_start: int, n: int, log_offsets: dict[str, int], log_dir: Path | None = None) -> tuple[list[int], list[dict]]:
    """Raw telemetry for n windows ending at q_start, q_start + 15, ... : what an SRE could see, nothing else.

    Used both by the generator (to record training data) and by ml/live.py (to score the present), so
    training and live prediction see exactly the same columns computed the same way.
    Returns (window end timestamps, one dict of '<service>__<name>' columns per window).
    """
    ends = [q_start + k * STRIDE_S for k in range(n)]  # the timestamps Prometheus evaluates at
    q_end = ends[-1]
    rows = [{} for _ in ends]

    for s in SERVICES:
        for name, q in metric_queries(s).items():
            series = prom_range(q, q_start, q_end)
            for row, t in zip(rows, ends):
                v = series.get(t, float("nan"))
                row[f"{s}__{name}"] = 0.0 if (name == "up" and v != v) else v
        for tgt in DOWNSTREAM[s]:
            for outcome in ("ok", "error"):
                series = prom_range(f'sum(rate(downstream_requests_total{{job="{s}",target="{tgt}",outcome="{outcome}"}}[{WINDOW_S}s]))',
                                    q_start, q_end)
                for row, t in zip(rows, ends):
                    row[f"{s}__call_{tgt}_{outcome}_rps"] = series.get(t, 0.0)

        logs = read_logs(s, log_offsets[s], q_start - WINDOW_S, q_end, log_dir)
        for row, t in zip(rows, ends):
            in_win = [r for r in logs if t - WINDOW_S < r["ts"] <= t]
            for name, match in LOG_COUNTERS.items():
                row[f"{s}__{name}"] = sum(1 for r in in_win if match(r))
            for tgt in DOWNSTREAM[s]:
                row[f"{s}__log_dep_{tgt}_fail"] = sum(1 for r in in_win if (m := DEP_FAIL.match(str(r.get("msg", "")))) and tgt in m.groups())

    return ends, rows
