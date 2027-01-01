"""Read-only views of the system: metrics, logs, deploys and the dependency graph.

Everything here is something an on-call engineer could look at. Nothing here can see the
injected fault: no fault-injection endpoint is called and no admin credential is held.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import re
import time
from collections import deque
from dataclasses import dataclass

import httpx
from prometheus_client.parser import text_string_to_metric_families

from .config import DEPENDENCIES, SERVICES, AgentConfig

IGNORED_ROUTES = {"/health", "/metrics"}


# ---------------------------------------------------------------- metrics

@dataclass
class Scrape:
    at: float
    samples: list[tuple[str, dict, float]]  # (name, labels, value)

    def total(self, name: str, **match) -> float:
        return sum(v for n, labels, v in self.samples if n == name and all(labels.get(k) == mv for k, mv in match.items()))

    def series(self, name: str) -> list[tuple[dict, float]]:
        return [(labels, v) for n, labels, v in self.samples if n == name]


def parse_metrics(text: str, at: float) -> Scrape:
    samples = []
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            samples.append((s.name, dict(s.labels), float(s.value)))
    return Scrape(at, samples)


def _histogram_quantile(q: float, buckets: dict[float, float]) -> float | None:
    """Prometheus-style quantile over cumulative bucket counts (le -> count)."""
    if not buckets:
        return None
    les = sorted(buckets)
    total = buckets[les[-1]]
    if total <= 0:
        return None
    rank = q * total
    prev_le, prev_count = 0.0, 0.0
    for le in les:
        count = buckets[le]
        if count >= rank:
            if le == float("inf"):
                return prev_le
            if count == prev_count:
                return le
            return prev_le + (le - prev_le) * (rank - prev_count) / (count - prev_count)
        prev_le, prev_count = le, count
    return les[-2] if len(les) > 1 else None


def summarize(service: str, a: Scrape | None, b: Scrape | None, version: str | None = None) -> dict:
    """Turn two scrapes into the numbers an SRE looks at: traffic, errors, latency, saturation."""
    if a is None or b is None:
        return {"service": service, "metrics_scrape": "FAILED (target down or not answering)"}
    dt = max(b.at - a.at, 1e-6)

    def delta(name, **m):
        return max(b.total(name, **m) - a.total(name, **m), 0.0)

    req = err = 0.0
    for labels, v in b.series("http_requests_total"):
        if labels.get("route") in IGNORED_ROUTES:
            continue
        before = a.total("http_requests_total", **labels)
        d = max(v - before, 0.0)
        req += d
        if labels.get("status", "").startswith("5"):
            err += d

    buckets: dict[float, float] = {}
    for labels, v in b.series("http_request_duration_seconds_bucket"):
        if labels.get("route") in IGNORED_ROUTES:
            continue
        le = float(labels["le"])
        buckets[le] = buckets.get(le, 0.0) + max(v - a.total("http_request_duration_seconds_bucket", **labels), 0.0)

    downstream = {}
    for labels, _ in b.series("downstream_requests_total"):
        t = labels["target"]
        downstream.setdefault(t, {"calls_per_s": 0.0, "errors_per_s": 0.0})
    for t in downstream:
        ok, bad = delta("downstream_requests_total", target=t, outcome="ok"), delta("downstream_requests_total", target=t, outcome="error")
        downstream[t] = {"calls_per_s": round((ok + bad) / dt, 2), "error_rate": round(bad / (ok + bad), 3) if ok + bad else 0.0}

    # Time a query takes once it has a connection: high when the database is slow, normal when a service only
    # leaks connections (its requests wait for the pool, but the queries that run are quick).
    db_buckets: dict[float, float] = {}
    for labels, v in b.series("db_query_duration_seconds_bucket"):
        le = float(labels["le"])
        db_buckets[le] = db_buckets.get(le, 0.0) + max(v - a.total("db_query_duration_seconds_bucket", **labels), 0.0)
    db_p95 = _histogram_quantile(0.95, db_buckets)

    rss_a, rss_b = a.total("process_resident_memory_bytes"), b.total("process_resident_memory_bytes")
    info = b.series("app_info")
    p50, p95 = _histogram_quantile(0.5, buckets), _histogram_quantile(0.95, buckets)
    return {
        "service": service,
        "version": info[0][0].get("version") if info else version,
        "window_s": round(dt, 1),
        "requests_per_s": round(req / dt, 2),
        "error_rate_5xx": round(err / req, 3) if req else 0.0,
        "latency_p50_ms": round(p50 * 1000) if p50 is not None else None,
        "latency_p95_ms": round(p95 * 1000) if p95 is not None else None,
        "cpu_cores_used": round(delta("process_cpu_seconds_total") / dt, 2),
        "memory_rss_mb": round(rss_b / 1e6),
        "memory_growth_mb_per_min": round((rss_b - rss_a) / 1e6 / dt * 60, 1),
        "db_pool": {
            "in_use": int(b.total("db_pool_in_use")),
            "max": int(b.total("db_pool_max")),
            "waiting": int(b.total("db_pool_waiting")),
        },
        "db_query_p95_ms": round(db_p95 * 1000) if db_p95 is not None else None,
        "downstream_calls": downstream,
    }


def memory_growth(history: list[tuple[float, float]]) -> tuple[float, float]:
    """Least-squares slope of RSS (MB/min) over (time, bytes) samples, and the seconds they span.

    Two samples 2 s apart turn a few MB of buffering into "30 MB/min"; a straight line through every
    sample of the last minute does not jump around like that."""
    if len(history) < 2:
        return 0.0, 0.0
    ts = [t for t, _ in history]
    mb = [v / 1e6 for _, v in history]
    mt, mm = sum(ts) / len(ts), sum(mb) / len(mb)
    var = sum((t - mt) ** 2 for t in ts)
    slope = sum((t - mt) * (m - mm) for t, m in zip(ts, mb)) / var if var else 0.0
    return round(slope * 60, 1), round(ts[-1] - ts[0], 1)


class ScrapeMetrics:
    """Metrics straight from each service's /metrics, sampled twice to get rates.

    RSS readings are kept across calls (last `history_s` seconds) so memory growth is a trend over
    up to a minute, not the difference of two readings. The first call samples until the readings span
    `min_growth_s` seconds."""

    source = "scrape"

    def __init__(self, cfg: AgentConfig, ttl: float = 8.0, history_s: float = 60.0, min_growth_s: float = 6.0):
        self.cfg = cfg
        self.ttl = ttl
        self.history_s = history_s
        self.min_growth_s = min_growth_s
        self._cache: dict[str, dict] = {}
        self._cached_at = 0.0
        self._rss: dict[str, deque] = {s: deque() for s in SERVICES}

    def _remember(self, service: str, scrape: Scrape | None) -> None:
        if scrape is None:
            return
        hist, rss = self._rss[service], scrape.total("process_resident_memory_bytes")
        if hist and rss < hist[-1][1] - 20e6:  # a big drop is a restart: the old trend no longer applies
            hist.clear()
        hist.append((scrape.at, rss))
        while hist and hist[0][0] < scrape.at - self.history_s:
            hist.popleft()

    def _scrape(self, service: str) -> Scrape | None:
        try:
            r = httpx.get(f"{self.cfg.service_urls[service]}/metrics", timeout=3)
            if r.status_code != 200:
                return None
            return parse_metrics(r.text, time.time())
        except httpx.HTTPError:
            return None

    def _sample_all(self) -> None:
        with cf.ThreadPoolExecutor(len(SERVICES)) as pool:
            first = dict(zip(SERVICES, pool.map(self._scrape, SERVICES)))
            for s in SERVICES:
                self._remember(s, first[s])
            while True:
                time.sleep(self.cfg.sample_seconds)
                second = dict(zip(SERVICES, pool.map(self._scrape, SERVICES)))
                for s in SERVICES:
                    self._remember(s, second[s])
                spans = [memory_growth(list(self._rss[s]))[1] for s in SERVICES if second[s] is not None]
                if not spans or min(spans) >= self.min_growth_s - 0.5 or self.cfg.sample_seconds <= 0:
                    break
        self._cache = {}
        for s in SERVICES:
            summary = summarize(s, first[s], second[s])
            if "metrics_scrape" not in summary:
                summary["memory_growth_mb_per_min"], summary["memory_growth_window_s"] = memory_growth(list(self._rss[s]))
            self._cache[s] = summary
        self._cached_at = time.time()

    def summary(self, service: str) -> dict:
        if service not in SERVICES:
            return {"error": f"unknown service {service!r}; metrics exist for {SERVICES} (postgres has no exporter)"}
        if time.time() - self._cached_at > self.ttl:
            self._sample_all()
        return self._cache[service]


class PrometheusMetrics:
    """The same summary, computed with PromQL against Prometheus (used under docker compose)."""

    source = "prometheus"

    def __init__(self, cfg: AgentConfig, window: str | None = None):
        self.url = cfg.prometheus_url.rstrip("/")
        # Short window so a fresh incident is not diluted by minutes of healthy history.
        self.window = window or os.getenv("PROM_WINDOW", "30s")

    def _q(self, query: str) -> list[dict]:
        r = httpx.get(f"{self.url}/api/v1/query", params={"query": query}, timeout=5)
        r.raise_for_status()
        return r.json()["data"]["result"]

    def _scalar(self, query: str) -> float | None:
        res = self._q(query)
        if not res:
            return None
        v = float(res[0]["value"][1])
        return None if v != v else v  # NaN -> None

    def summary(self, service: str) -> dict:
        if service not in SERVICES:
            return {"error": f"unknown service {service!r}; metrics exist for {SERVICES} (postgres has no exporter)"}
        j, w = f'job="{service}"', self.window
        up = self._scalar(f"up{{{j}}}")
        if not up:
            return {"service": service, "metrics_scrape": "FAILED (Prometheus target down)"}
        sel = f'{j},route!~"/health|/metrics"'
        rps = self._scalar(f"sum(rate(http_requests_total{{{sel}}}[{w}]))") or 0.0
        err = self._scalar(f'sum(rate(http_requests_total{{{sel},status=~"5.."}}[{w}]))') or 0.0

        def quant(q):
            v = self._scalar(f"histogram_quantile({q}, sum by (le) (rate(http_request_duration_seconds_bucket{{{sel}}}[{w}])))")
            return round(v * 1000) if v is not None else None

        db_p95 = self._scalar(f"histogram_quantile(0.95, sum by (le) (rate(db_query_duration_seconds_bucket{{{j}}}[{w}])))")
        downstream = {}
        for row in self._q(f"sum by (target, outcome) (rate(downstream_requests_total{{{j}}}[{w}]))"):
            d = downstream.setdefault(row["metric"]["target"], {"ok": 0.0, "error": 0.0})
            d[row["metric"]["outcome"]] = float(row["value"][1])
        info = self._q(f"app_info{{{j}}}")
        rss = self._scalar(f"process_resident_memory_bytes{{{j}}}") or 0.0
        return {
            "service": service,
            "version": info[0]["metric"].get("version") if info else None,
            "window_s": int(self.window.rstrip("s")) if self.window.endswith("s") else self.window,
            "requests_per_s": round(rps, 2),
            "error_rate_5xx": round(err / rps, 3) if rps else 0.0,
            "latency_p50_ms": quant(0.5),
            "latency_p95_ms": quant(0.95),
            "cpu_cores_used": round(self._scalar(f"rate(process_cpu_seconds_total{{{j}}}[{w}])") or 0.0, 2),
            "memory_rss_mb": round(rss / 1e6),
            "memory_growth_mb_per_min": round((self._scalar(f"deriv(process_resident_memory_bytes{{{j}}}[{w}])") or 0.0) * 60 / 1e6, 1),
            "db_pool": {
                "in_use": int(self._scalar(f"db_pool_in_use{{{j}}}") or 0),
                "max": int(self._scalar(f"db_pool_max{{{j}}}") or 0),
                "waiting": int(self._scalar(f"db_pool_waiting{{{j}}}") or 0),
            },
            "db_query_p95_ms": round(db_p95 * 1000) if db_p95 is not None else None,
            "downstream_calls": {
                t: {"calls_per_s": round(d["ok"] + d["error"], 2),
                    "error_rate": round(d["error"] / (d["ok"] + d["error"]), 3) if d["ok"] + d["error"] else 0.0}
                for t, d in downstream.items()
            },
        }


def make_metrics(cfg: AgentConfig):
    return PrometheusMetrics(cfg) if cfg.prometheus_url else ScrapeMetrics(cfg)


# ---------------------------------------------------------------- logs

_NUM = re.compile(r"\b\d+(\.\d+)?\b")


def read_logs(log_dir: str, service: str, since: float, min_level: str = "WARNING",
              max_groups: int = 12, tail_bytes: int = 4_000_000) -> dict:
    """Warnings and errors since `since`, grouped so repeated lines show up once with a count."""
    order = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
    floor = order.get(min_level.upper(), 30)
    path = os.path.join(log_dir, f"{service}.log")
    if not os.path.exists(path):
        return {"service": service, "error": "no log file for this service"}
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(f.tell() - tail_bytes, 0))
        lines = f.read().decode("utf-8", "replace").splitlines()
    groups: dict[tuple, dict] = {}
    total = 0
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("ts", 0) < since or order.get(e.get("level"), 0) < floor:
            continue
        total += 1
        detail = {k: v for k, v in e.items() if k not in ("ts", "service", "level", "msg")}
        key = (e["level"], e["msg"], _NUM.sub("N", str(detail.get("error", ""))), detail.get("target"))
        g = groups.get(key)
        if g is None:
            groups[key] = {"level": e["level"], "msg": e["msg"], "count": 1, "first_ts": e["ts"], "last_ts": e["ts"], "example": detail}
        else:
            g["count"] += 1
            g["last_ts"] = e["ts"]
    now = time.time()
    out = sorted(groups.values(), key=lambda g: (-g["count"], g["first_ts"]))[:max_groups]
    for g in out:
        g["first_seen_s_ago"] = round(now - g.pop("first_ts"))
        g["last_seen_s_ago"] = round(now - g.pop("last_ts"))
    return {"service": service, "since_s_ago": round(now - since), "matching_lines": total, "groups": out}


# ---------------------------------------------------------------- deploys and topology

def recent_deploys(cfg: AgentConfig, since: float, service: str | None = None) -> dict:
    """Deploy history from each service's deploy record (what a CD system would show)."""
    now = time.time()
    out = {}
    for s in [service] if service else SERVICES:
        if s not in SERVICES:
            return {"error": f"unknown service {s!r}"}
        try:
            info = httpx.get(f"{cfg.service_urls[s]}/admin/info", timeout=3).json()
        except (httpx.HTTPError, ValueError):
            out[s] = {"error": "deploy record unavailable"}
            continue
        out[s] = {
            "current_version": info["version"],
            "deploys_in_window": [
                {"version": d["version"], "note": d["note"], "s_ago": round(now - d["at"])}
                for d in info["deploys"] if d["at"] >= since
            ],
        }
    return out


def dependency_graph() -> dict:
    callers = {n: [c for c, deps in DEPENDENCIES.items() if n in deps] for n in DEPENDENCIES}
    return {"depends_on": DEPENDENCIES, "called_by": callers,
            "note": "orders is the entry point; an outage in a dependency shows up as errors in its callers"}


def health(cfg: AgentConfig, service: str) -> dict:
    try:
        r = httpx.get(f"{cfg.service_urls[service]}/health", timeout=2)
        if r.status_code == 200:
            return {"status": "up", "version": r.json().get("version")}
        return {"status": f"unhealthy (HTTP {r.status_code})"}
    except httpx.HTTPError as exc:
        return {"status": f"unreachable ({type(exc).__name__})"}
