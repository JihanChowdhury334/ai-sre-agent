"""Read back which Prometheus alert rules were firing at the end of every generated window.

Prometheus evaluated the rules in deploy/prometheus/alerts.yml live while the episodes ran, so this is
exactly what the existing alerting would have said, on the same windows the ML detectors are tested on.
The result is cached in data/prom_alerts.parquet so later evaluations do not need Prometheus running.

    python ml/fetch_alerts.py
"""
import sys
from pathlib import Path

import httpx
import pandas as pd

ML = Path(__file__).resolve().parent
sys.path.insert(0, str(ML))
from dataset import DATA, load_windows  # noqa: E402

PROM = "http://localhost:9090"
STEP = 15


def firing_at(start: float, end: float) -> dict[int, list[str]]:
    """Alert names firing at each step between start and end (inclusive)."""
    r = httpx.get(f"{PROM}/api/v1/query_range", timeout=20, params={
        "query": 'ALERTS{alertstate="firing"}', "start": start, "end": end, "step": STEP})
    r.raise_for_status()
    out: dict[int, list[str]] = {}
    for series in r.json()["data"]["result"]:
        for t, _ in series["values"]:
            out.setdefault(round(float(t)), []).append(series["metric"]["alertname"])
    return out


def main() -> int:
    w = load_windows()
    cache = DATA / "prom_alerts.parquet"
    old = pd.read_parquet(cache) if cache.exists() else pd.DataFrame(columns=["meta_episode", "meta_window", "alerts"])
    done = set(old.meta_episode)
    rows = []
    for ep, g in w.groupby("meta_episode"):
        if ep in done:
            continue
        fired = firing_at(g.meta_window_end.min(), g.meta_window_end.max())
        for _, r in g.iterrows():
            rows.append({"meta_episode": ep, "meta_window": r.meta_window,
                         "alerts": ",".join(sorted(set(fired.get(round(r.meta_window_end), []))))})
    new = pd.concat([old, pd.DataFrame(rows)], ignore_index=True) if rows else old
    new.to_parquet(cache, index=False)
    print(f"{len(rows)} windows added, {len(new)} cached, {int((new.alerts != '').sum())} with an alert firing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
