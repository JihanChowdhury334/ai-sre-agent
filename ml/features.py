"""Turn raw telemetry windows into model features.

Input: the windows from ml/generate.py (one row per 30 s window, raw columns '<service>__<name>').
Output: one row per window with only numeric feature columns, all named '<group>:<name>' so a feature's
origin is visible in feature-importance plots, e.g. 'orders:err_ratio' or 'global:services_with_slow_db'.

Rules every feature follows:
- It uses only telemetry columns (never label_* or meta_*), so no answer can leak in.
- It looks only at the current window and EARLIER windows of the same episode (a running stream), never at
  later ones, so a model could compute it live.
- Undefined values (for example latency of a service that is down) become 0. The 'up' feature says why.

    from features import build_features
    X = build_features(windows)        # pandas DataFrame, same index as windows
"""
import numpy as np
import pandas as pd

SERVICES = ["users", "orders", "payments"]
CALLERS = {"users": ["orders"], "payments": ["orders"], "orders": []}  # who calls whom (the dependency map)
DOWNSTREAM = {"orders": ["users", "payments"], "users": [], "payments": []}
WINDOW_S = 30
HISTORY = 4          # windows of history for rolling statistics (about the last minute)
SLOW_DB_MS = 100     # a DB p95 above this counts as slow for the cross-service signal


def _ratio(num: pd.Series, den: pd.Series) -> pd.Series:
    """num / den, or 0 where den is 0 or missing."""
    return (num / den.where(den > 0)).fillna(0.0)


def current_window(w: pd.DataFrame, s: str) -> dict[str, pd.Series]:
    """What the service looks like right now, in this window.

    up            1 if Prometheus could scrape the service for the whole window, else 0.
    rps           requests per second it served.
    err_ratio     share of its responses that were 5xx (0 to 1).
    p50_ms/p95_ms median and 95th percentile latency.
    cpu           CPU cores in use.
    rss_mb        memory in use.
    rss_slope     memory growth in MB per minute inside this window (a leak shows up here first).
    pool_util     share of DB connections checked out (0 to 1); 1 means the pool is exhausted.
    pool_waiting  requests queued waiting for a DB connection.
    db_p95_ms     95th percentile time of its database queries.
    *_per_req     log lines of a kind divided by requests served, so busy and quiet periods compare fairly.
    crash_logs    'worker process exited' lines (a crash leaves one line, so this is a count, not a rate).
    """
    c = lambda name: w[f"{s}__{name}"].astype(float)  # noqa: E731
    reqs = c("rps") * WINDOW_S
    return {
        "up": c("up").fillna(0.0),
        "rps": c("rps").fillna(0.0),
        "err_ratio": _ratio(c("err_rps"), c("rps")),
        "p50_ms": c("p50_ms").fillna(0.0),
        "p95_ms": c("p95_ms").fillna(0.0),
        "cpu": c("cpu").fillna(0.0),
        "rss_mb": c("rss_mb").fillna(0.0),
        "rss_slope": c("rss_slope_mb_min").fillna(0.0),
        "pool_util": _ratio(c("pool_in_use"), c("pool_max")),
        "pool_waiting": c("pool_waiting").fillna(0.0),
        "db_p95_ms": c("db_p95_ms").fillna(0.0),
        "error_logs_per_req": _ratio(c("log_error"), reqs),
        "slow_query_per_req": _ratio(c("log_slow_query"), reqs),
        "pool_timeout_per_req": _ratio(c("log_pool_timeout"), reqs),
        "unhandled_per_req": _ratio(c("log_unhandled"), reqs),
        "crash_logs": c("log_crash").fillna(0.0),
    }


def history(cur: pd.Series, episode: pd.Series) -> dict[str, pd.Series]:
    """How the current value compares with the recent past of the same episode.

    delta  change since the previous window. Sudden jumps (a deploy, a crash) show up here.
    mean   average over the previous HISTORY windows, not counting this one: the "normal" level.
    std    spread over those windows: how noisy this signal usually is.
    z      (current - mean) / std: how unusual the current value is for this stream. Std has a small
           floor so a perfectly flat history does not divide by zero.
    """
    g = cur.groupby(episode)
    prev = g.shift(1)
    past = g.transform(lambda x: x.shift(1).rolling(HISTORY, min_periods=1).mean())
    spread = g.transform(lambda x: x.shift(1).rolling(HISTORY, min_periods=2).std())
    floor = np.maximum(0.05 * past.abs(), 1e-3)
    return {
        "delta": (cur - prev).fillna(0.0),
        "mean": past.fillna(cur),
        "std": spread.fillna(0.0),
        "z": ((cur - past) / np.maximum(spread.fillna(0.0), floor)).fillna(0.0).clip(-50, 50),
    }


def deploy_recency(w: pd.DataFrame, s: str) -> dict[str, pd.Series]:
    """Was there a deploy on this service recently?

    deploy_now          a deploy happened inside this window.
    deploy_last_90s     a deploy happened in this window or the previous 4 (windows overlap, so ~90 s).
    windows_since_deploy  how many windows ago the latest deploy was (capped at 10; 10 means none seen).
    """
    d = (w[f"{s}__deploys"].fillna(0) > 0).astype(float)
    ep = w["meta_episode"]
    recent = d.groupby(ep).transform(lambda x: x.rolling(HISTORY + 1, min_periods=1).max())

    def since(x: pd.Series) -> pd.Series:
        out, last = [], None
        for k, v in enumerate(x):
            if v > 0:
                last = k
            out.append(10.0 if last is None else min(10.0, k - last))
        return pd.Series(out, index=x.index)

    return {"deploy_now": d, "deploy_last_90s": recent, "windows_since_deploy": d.groupby(ep).transform(since)}


def dependency_signals(w: pd.DataFrame, s: str) -> dict[str, pd.Series]:
    """What the dependency map adds.

    callers_see_errors  for a service others call (users, payments): the share of calls to it that its
                        callers saw fail. A broken dependency is seen from the outside too.
    downstream_err_max  for a service that calls others (orders): the worst failure share among its calls.
                        High here means "my errors may be someone else's fault".
    """
    out = {}
    callers = CALLERS[s]
    if callers:
        ok = sum(w[f"{c}__call_{s}_ok_rps"].fillna(0) for c in callers)
        bad = sum(w[f"{c}__call_{s}_error_rps"].fillna(0) for c in callers)
        out["callers_see_errors"] = _ratio(bad, ok + bad)
    else:
        out["callers_see_errors"] = pd.Series(0.0, index=w.index)
    if DOWNSTREAM[s]:
        shares = [_ratio(w[f"{s}__call_{t}_error_rps"].fillna(0), w[f"{s}__call_{t}_ok_rps"].fillna(0) + w[f"{s}__call_{t}_error_rps"].fillna(0))
                  for t in DOWNSTREAM[s]]
        out["downstream_err_max"] = pd.concat(shares, axis=1).max(axis=1)
    else:
        out["downstream_err_max"] = pd.Series(0.0, index=w.index)
    return out


def global_signals(per_service: dict[str, dict[str, pd.Series]]) -> dict[str, pd.Series]:
    """Signals across all services at once.

    services_with_slow_db   how many services see slow DB queries (p95 above SLOW_DB_MS). A slow database
                            hits everyone; a single service's own problem usually hits one.
    services_down           how many services failed a scrape in this window.
    services_with_errors    how many services return more than 5% errors.
    max_err_ratio           the worst error share among services.
    """
    def count(cond):
        return sum(cond(per_service[s]).astype(float) for s in SERVICES)
    return {
        "services_with_slow_db": count(lambda f: f["db_p95_ms"] > SLOW_DB_MS),
        "services_down": count(lambda f: f["up"] < 1),
        "services_with_errors": count(lambda f: f["err_ratio"] > 0.05),
        "max_err_ratio": pd.concat([per_service[s]["err_ratio"] for s in SERVICES], axis=1).max(axis=1),
    }


# Signals that get delta / mean / std / z history features (the rest are used as they are).
WITH_HISTORY = ["rps", "err_ratio", "p95_ms", "cpu", "rss_mb", "pool_util", "db_p95_ms"]


def build_features(w: pd.DataFrame) -> pd.DataFrame:
    """All features for every window. Rows must be sorted by episode, then window (load_windows does this)."""
    ep = w["meta_episode"]
    cols: dict[str, pd.Series] = {}
    per_service = {}
    for s in SERVICES:
        cur = current_window(w, s)
        per_service[s] = cur
        for name, v in cur.items():
            cols[f"{s}:{name}"] = v
        for name in WITH_HISTORY:
            for kind, v in history(cur[name], ep).items():
                if kind != "mean":  # the mean is only an ingredient; delta, std and z carry the information
                    cols[f"{s}:{name}_{kind}"] = v
        for name, v in {**deploy_recency(w, s), **dependency_signals(w, s)}.items():
            cols[f"{s}:{name}"] = v
    for name, v in global_signals(per_service).items():
        cols[f"global:{name}"] = v
    X = pd.DataFrame(cols, index=w.index).astype(float)
    return X.replace([np.inf, -np.inf], 0.0).fillna(0.0)


def feature_names(X: pd.DataFrame) -> list[str]:
    return list(X.columns)
