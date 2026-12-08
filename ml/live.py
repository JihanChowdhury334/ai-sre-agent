"""Read the last few minutes of telemetry in the same shape as the training windows.

    from live import recent_windows
    w = recent_windows()        # 11 windows, the last one ends now

Only Prometheus and the service log files are read (what an SRE sees). The columns are produced by the same
function the data generator uses (telemetry_export.telemetry_rows), so live features match training features.
"""
import os
import time
from pathlib import Path

import pandas as pd

import telemetry_export
from telemetry_export import SERVICES, STRIDE_S, telemetry_rows

N_WINDOWS = 11          # same as one training episode: enough history for every rolling feature
LOG_TAIL_BYTES = 4_000_000


def _log_offsets(log_dir: Path) -> dict[str, int]:
    """Start reading each log near its end; the windows only cover the last few minutes."""
    out = {}
    for s in SERVICES:
        size = (log_dir / f"{s}.log").stat().st_size if (log_dir / f"{s}.log").exists() else 0
        out[s] = max(0, size - LOG_TAIL_BYTES)
    return out


def recent_windows(now: float | None = None, n: int = N_WINDOWS) -> pd.DataFrame:
    """Raw telemetry windows, oldest first, the last ending at `now` (default: a second ago)."""
    if os.getenv("PROMETHEUS_URL"):
        telemetry_export.PROM = os.environ["PROMETHEUS_URL"]
    log_dir = Path(os.getenv("LOG_DIR", str(telemetry_export.ROOT / "logs")))
    end = int((now or time.time()) - 1)
    ends, rows = telemetry_rows(end - (n - 1) * STRIDE_S, n, _log_offsets(log_dir), log_dir=log_dir)
    w = pd.DataFrame(rows)
    w["meta_episode"] = 0
    w["meta_window"] = range(n)
    w["meta_window_end"] = [float(t) for t in ends]
    return w
