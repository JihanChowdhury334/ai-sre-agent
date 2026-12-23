"""Lookup of similar past incidents (retrieval), so the agent can see how something like this ended before.

An incident is described by what the agent read before it touched anything: which metrics were out of range in
which service, the log messages and the deploys. The alert text is left out, because the same alert has many causes: on
dev incidents the best match had the right fault type in 37 of 38 cases without it and in 34 with it. The same function describes a past incident and the
current one, so the two can be compared. Similarity is TF-IDF with cosine: a finding that few past incidents share
(slow queries) counts for more than one most of them share (high latency). No embedding model is needed, because
the descriptions use a small fixed vocabulary instead of free text.

Safety: log text can change WHICH past incidents are found, never what they say, and a past incident is only a hint.
Every fix still has to pass the evidence gate.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from .evidence import CPU_CORES, ERROR_RATE, GROWTH_MB_PER_MIN, RSS_MB

HISTORY_FILE = Path(__file__).with_name("past_incidents.json")  # built by eval/build_history.py
P95_MS = 100         # the healthy limit in the get_service_metrics description
MIN_SIMILARITY = 0.2


def findings(steps: list[dict], rss_limit_mb: float = RSS_MB) -> list[str]:
    """What an investigation had found before its first fix, as short phrases such as 'orders: db pool full'."""
    out = set()
    for step in steps:
        if step["tool"] == "propose_remediation":
            break  # later readings show the effect of the fix, not the incident
        result = step.get("result") or {}
        if step["tool"] == "get_service_metrics" and "service" in step["args"]:
            out |= {f"{step['args']['service']}: {x}" for x in _metric_findings(result, rss_limit_mb)}
        elif step["tool"] == "get_error_logs":
            for g in result.get("groups", []):
                error = str((g.get("example") or {}).get("error", "")).split(":")[0]
                out.add(f"{step['args'].get('service')}: log {g['msg']}" + (f" ({error})" if error else ""))
        elif step["tool"] == "get_recent_deploys":
            out |= {f"{s}: deployed just before" for s, d in result.items()
                    if isinstance(d, dict) and d.get("deploys_in_window")}
    return sorted(out)


def _metric_findings(m: dict, rss_limit_mb: float) -> list[str]:
    if "metrics_scrape" in m:
        return ["not answering"]
    pool = m.get("db_pool") or {}
    out = []
    if (m.get("memory_rss_mb") or 0) > rss_limit_mb:
        out.append("memory high")
    if (m.get("memory_growth_mb_per_min") or 0) > GROWTH_MB_PER_MIN:
        out.append("memory growing")
    if (m.get("cpu_cores_used") or 0) > CPU_CORES:
        out.append("cpu high")
    if pool.get("max") and (pool.get("in_use", 0) >= pool["max"] or pool.get("waiting", 0) > 0):
        out.append("db pool full")
    if (m.get("error_rate_5xx") or 0) > ERROR_RATE:
        out.append("returning errors")
    if (m.get("latency_p95_ms") or 0) > P95_MS:
        out.append("slow")
    out += [f"calls to {d} failing" for d, c in (m.get("downstream_calls") or {}).items()
            if (c.get("error_rate") or 0) > ERROR_RATE]
    return out or ["healthy"]


def _terms(found: list[str]) -> Counter:
    """Each finding counts twice: with its service, and without, so a leak in users can match a leak in orders."""
    terms = Counter()
    for f in found:
        terms.update([f, f"any: {f.split(': ', 1)[1]}"])
    return terms


class History:
    def __init__(self, records: list[dict]):
        self.records = records
        docs = [_terms(r["findings"]) for r in records]
        seen_in = Counter(t for d in docs for t in d)
        self._idf = {t: math.log((1 + len(docs)) / (1 + n)) + 1 for t, n in seen_in.items()}
        self._vectors = [self._vector(d) for d in docs]

    @classmethod
    def load(cls, path: Path | str = HISTORY_FILE) -> "History":
        return cls(json.loads(Path(path).read_text())["incidents"])

    def _vector(self, terms: Counter) -> dict[str, float]:
        v = {t: n * self._idf[t] for t, n in terms.items() if t in self._idf}
        length = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / length for t, x in v.items()}

    def similar(self, found: list[str], k: int = 3) -> list[dict]:
        """The k most similar past incidents, best first."""
        q = self._vector(_terms(found))
        scored = [(sum(x * v.get(t, 0.0) for t, x in q.items()), r) for v, r in zip(self._vectors, self.records)]
        scored.sort(key=lambda p: -p[0])
        return [{**r, "similarity": round(score, 2)} for score, r in scored[:k] if score >= MIN_SIMILARITY]
