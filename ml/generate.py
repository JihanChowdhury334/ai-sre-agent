"""Generate labelled incident data for the ML layer.

Each *episode* is one short, self-contained incident (or non-incident):

  1. Restart the users, orders and payments containers for real, then reset them to the stable version,
     so every episode starts clean.
  2. Start k6 with a random traffic shape (base rate, slow drift, noise, sometimes a spike).
  3. Warm up for WARMUP_S, then record RECORD_S of telemetry.
  4. At a random moment inside the recording, inject one random fault with a random intensity
     (or nothing at all). Sometimes add a decoy: a harmless deploy or a traffic spike.
  5. Cut the recording into overlapping windows (WINDOW_S long, one every STRIDE_S) and export, per window
     and per service, what an SRE would see: Prometheus metrics, log counts and deploy events.

Labels come ONLY from this script's own record of what it injected and when (data/episodes/ep_*.json).
The telemetry columns are read from Prometheus and the service logs and never from the chaos endpoint.

Output: data/episodes/ep_00042.parquet (one row per window) and data/episodes/ep_00042.json (its chaos log entry).
Resumable: episode i is fully decided by (seed, i), and episodes already on disk are skipped.

    python ml/generate.py --episodes 300          # about 3.6 min per episode, see DATA.md
    python ml/generate.py --episodes 300 --start 120
"""
import argparse
import json
import math
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
from stack import admin, restart_containers  # noqa: E402

SERVICES = ["users", "orders", "payments"]
DOWNSTREAM = {"orders": ["users", "payments"], "users": [], "payments": []}  # the dependency map
DATA = ROOT / "data"
PROM = "http://localhost:9090"

WARMUP_S = 20       # traffic runs this long before recording starts
RECORD_S = 180      # recorded part of an episode
WINDOW_S = 30       # length of one window
STRIDE_S = 15       # a new window every 15 s (windows overlap by half)
MIN_ACTIVE_S = 10   # a window counts as an incident once the fault has been active this long inside it

# How each injected fault is named in the labels (the same names the agent uses).
FAULT_LABEL = {"memory_leak": "memory_leak", "cpu_hog": "cpu_saturation", "db_conn_leak": "db_connection_leak",
               "slow_db": "db_slow", "bad_deploy": "bad_deploy", "unavailable": "service_down"}


# ---------------------------------------------------------------- episode plan (labels live here)

def plan_episode(seed: int, i: int) -> dict:
    """Decide everything about episode i up front, from a random generator seeded with (seed, i)."""
    rng = random.Random(f"{seed}-{i}")
    fault = None if rng.random() < 0.2 else rng.choice(list(FAULT_LABEL))
    target = "postgres" if fault == "slow_db" else rng.choice(SERVICES)
    params, intensity = {}, None
    if fault == "memory_leak":
        intensity = rng.uniform(0, 1)
        params = {"chunk_mb": round(0.2 + 2.3 * intensity, 2)}
    elif fault == "cpu_hog":
        intensity = rng.uniform(0, 1)
        params = {"burn_ms": round(8 + 72 * intensity)}
    elif fault == "slow_db":
        intensity = rng.uniform(0, 1)
        params = {"delay_s": round(0.1 + 0.6 * intensity, 2)}
    elif fault == "bad_deploy":
        intensity = rng.uniform(0, 1)
        params = {"error_rate": round(0.08 + 0.52 * intensity, 2), "version": f"v1.{rng.randint(5, 9)}.{rng.randint(0, 9)}"}
    if not fault:
        target = None

    decoys = []
    if rng.random() < (0.5 if fault is None else 0.3):
        kind = rng.choice(["deploy", "spike"])
        at = round(rng.uniform(15, RECORD_S - 30))
        if kind == "deploy":
            svc = rng.choice(SERVICES)
            decoys.append({"kind": "deploy", "service": svc, "at_s": at,
                           "version": f"v1.{rng.randint(5, 9)}.{rng.randint(0, 9)}"})
        else:
            decoys.append({"kind": "spike", "at_s": at, "len_s": rng.choice([20, 30]), "factor": round(rng.uniform(1.8, 3.0), 2)})

    base = rng.uniform(10, 30)
    return {
        "episode": i, "seed": seed,
        "fault": fault, "target": target, "params": params,
        "intensity": None if intensity is None else round(intensity, 3),
        "fault_at_s": round(rng.uniform(45, 120)) if fault else None,  # seconds after recording starts
        "decoys": decoys,
        "traffic": {"base_rps": round(base, 1), "drift": round(rng.uniform(0, 0.25), 2),
                    "period_s": rng.choice([60, 90, 120, 180]), "phase": round(rng.uniform(0, 6.28), 2),
                    "noise": round(rng.uniform(0.05, 0.2), 2), "noise_seed": rng.randint(0, 10**6)},
    }


def k6_stages(plan: dict) -> list[dict]:
    """Traffic shape in 5 s steps: base rate x slow sine drift x random noise, x factor during a spike."""
    t = plan["traffic"]
    rng = random.Random(t["noise_seed"])
    spikes = [d for d in plan["decoys"] if d["kind"] == "spike"]
    stages, step = [], 5
    total = WARMUP_S + RECORD_S + 10
    for s in range(0, total, step):
        rec_t = s - WARMUP_S
        rate = t["base_rps"] * (1 + t["drift"] * math.sin(t["phase"] + 2 * math.pi * s / t["period_s"]))
        rate *= 1 + rng.uniform(-t["noise"], t["noise"])
        for sp in spikes:
            if sp["at_s"] <= rec_t < sp["at_s"] + sp["len_s"]:
                rate *= sp["factor"]
        stages.append({"target": max(2, round(rate)), "duration": f"{step}s"})
    return stages


# ---------------------------------------------------------------- running an episode

def reset_stack() -> None:
    """Real container restarts, then put every service back on its stable version with no fault."""
    restart_containers(SERVICES)
    for s in SERVICES:
        admin(s, "POST", "/admin/reset", {})


def start_k6(stages: list[dict]) -> subprocess.Popen:
    subprocess.run(["docker", "rm", "-f", "gen-k6"], capture_output=True)
    return subprocess.Popen(
        ["docker", "compose", "--profile", "load", "run", "--rm", "--name", "gen-k6", "-e", f"STAGES={json.dumps(stages)}",
         "k6", "run", "--quiet", "--no-summary", "/scripts/k6_shape.js"],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop_k6(proc: subprocess.Popen) -> None:
    subprocess.run(["docker", "rm", "-f", "gen-k6"], capture_output=True)
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()


def inject(plan: dict) -> None:
    """The chaos actions. Uses the admin token; only this generator (never the models) does this."""
    if plan["fault"] == "slow_db":
        for s in SERVICES:  # a slow database is felt by every service at once
            admin(s, "POST", "/admin/chaos", {"fault": "slow_db", "params": plan["params"]})
    else:
        admin(plan["target"], "POST", "/admin/chaos", {"fault": plan["fault"], "params": plan["params"]})


def run_episode(plan: dict) -> dict:
    """Run one episode and return its chaos-log entry with absolute timestamps."""
    reset_stack()
    log_offsets = {s: (DATA.parent / "logs" / f"{s}.log").stat().st_size for s in SERVICES}
    k6 = start_k6(k6_stages(plan))
    try:
        time.sleep(WARMUP_S)
        rec_start = time.time()
        events = []  # (seconds after rec_start, action)
        if plan["fault"]:
            events.append((plan["fault_at_s"], "fault"))
        for d in plan["decoys"]:
            if d["kind"] == "deploy":
                events.append((d["at_s"], "deploy"))
        log = {"fault_at": None, "decoy_deploy_at": None}
        for at, what in sorted(events):
            time.sleep(max(0.0, rec_start + at - time.time()))
            if what == "fault":
                inject(plan)
                log["fault_at"] = time.time()
            else:
                d = next(d for d in plan["decoys"] if d["kind"] == "deploy")
                admin(d["service"], "POST", "/admin/deploy", {"version": d["version"], "note": "config change"})
                log["decoy_deploy_at"] = time.time()
        time.sleep(max(0.0, rec_start + RECORD_S - time.time()))
        time.sleep(6)  # let Prometheus take its last scrape of the final window
    finally:
        stop_k6(k6)
    return {**plan, "rec_start": rec_start, "rec_end": rec_start + RECORD_S, **log, "log_offsets": log_offsets}


# ---------------------------------------------------------------- telemetry export (no chaos state here)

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


def window_labels(ep: dict, window_end: float) -> dict:
    """Labels for the window (window_end - WINDOW_S, window_end], from the chaos log entry only.

    A window is an incident once the fault has been active for at least MIN_ACTIVE_S inside it, so a fault
    that starts in the last few seconds of a window does not count yet (there is almost nothing to see).
    """
    fault_at = ep["fault_at"]
    active = 0.0 if not fault_at else max(0.0, window_end - max(window_end - WINDOW_S, fault_at))
    incident = active >= MIN_ACTIVE_S
    return {
        "label_is_incident": incident,
        "label_faulty_service": ep["target"] if incident else "none",
        "label_fault_type": FAULT_LABEL[ep["fault"]] if incident else "none",
        "label_fault_age_s": (window_end - fault_at) if fault_at else float("nan"),
    }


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


def export_windows(ep: dict) -> pd.DataFrame:
    """One row per window: telemetry columns '<service>__<name>', then label_* and meta_* columns."""
    n = int((RECORD_S - WINDOW_S) / STRIDE_S) + 1
    ends, rows = telemetry_rows(round(ep["rec_start"] + WINDOW_S), n, ep["log_offsets"])

    # Labels: only from the generator's record of what it injected and when.
    for k, (row, t) in enumerate(zip(rows, ends)):
        row.update(window_labels(ep, t))
        row.update({
            "meta_episode": ep["episode"],
            "meta_window": k,
            "meta_window_end": float(t),
            "meta_t_s": round(t - ep["rec_start"], 1),
            "meta_episode_fault": FAULT_LABEL[ep["fault"]] if ep["fault"] else "none",
            "meta_episode_target": ep["target"] or "none",
            "meta_intensity": ep["intensity"] if ep["intensity"] is not None else float("nan"),
            "meta_decoy": ",".join(d["kind"] for d in ep["decoys"]) or "none",
            "meta_base_rps": ep["traffic"]["base_rps"],
        })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- main loop

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--episodes", type=int, default=300, help="run episodes start .. episodes-1")
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(DATA))
    ap.add_argument("--plan-only", action="store_true", help="print the plans and exit (no stack needed)")
    args = ap.parse_args()

    out = Path(args.out)
    (out / "episodes").mkdir(parents=True, exist_ok=True)
    for i in range(args.start, args.episodes):
        plan = plan_episode(args.seed, i)
        if args.plan_only:
            print(json.dumps(plan))
            continue
        path = out / "episodes" / f"ep_{i:05d}.parquet"
        if path.exists():
            continue
        t0 = time.time()
        ep = run_episode(plan)
        df = export_windows(ep)
        (out / "episodes" / f"ep_{i:05d}.json").write_text(json.dumps(ep, indent=1))  # this episode's chaos log entry
        tmp = path.with_suffix(".tmp")
        df.to_parquet(tmp, index=False)
        tmp.rename(path)  # write-then-rename: a crash never leaves a half-written episode behind
        print(f"[{i}] {plan['fault'] or 'none':12} {plan['target'] or '-':9} decoys={len(plan['decoys'])} "
              f"windows={len(df)} incident={int(df['label_is_incident'].sum())} ({time.time() - t0:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
