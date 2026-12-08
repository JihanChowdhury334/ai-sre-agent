"""Features must not see labels and must not look at future windows."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))

from features import SERVICES, build_features  # noqa: E402

RAW = ["up", "rps", "err_rps", "p50_ms", "p95_ms", "cpu", "rss_mb", "rss_slope_mb_min", "pool_in_use", "pool_waiting",
       "pool_max", "db_p95_ms", "log_warning", "log_error", "log_critical", "log_slow_query", "log_pool_timeout",
       "log_unhandled", "log_crash", "deploys"]


def fake_windows(episodes: int = 3, windows: int = 11, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for e in range(episodes):
        for k in range(windows):
            row = {"meta_episode": e, "meta_window": k, "label_is_incident": bool(rng.random() < 0.5),
                   "label_faulty_service": "orders", "label_fault_type": "memory_leak", "meta_episode_fault": "memory_leak"}
            for s in SERVICES:
                for r in RAW:
                    row[f"{s}__{r}"] = float(rng.random() * 10)
                row[f"{s}__up"] = 1.0
                row[f"{s}__pool_max"] = 5.0
            for t in ("users", "payments"):
                for o in ("ok", "error"):
                    row[f"orders__call_{t}_{o}_rps"] = float(rng.random() * 5)
                row[f"orders__log_dep_{t}_fail"] = 0.0
            rows.append(row)
    return pd.DataFrame(rows)


def test_features_ignore_labels_and_meta():
    w = fake_windows()
    X1 = build_features(w)
    w2 = w.copy()
    w2["label_is_incident"] = ~w2["label_is_incident"]
    w2["label_faulty_service"] = "payments"
    w2["label_fault_type"] = "cpu_saturation"
    w2["meta_episode_fault"] = "none"
    pd.testing.assert_frame_equal(X1, build_features(w2))


def test_features_do_not_look_ahead():
    w = fake_windows()
    X1 = build_features(w)
    w2 = w.copy()
    late = (w2.meta_episode == 1) & (w2.meta_window >= 6)
    for c in [c for c in w2.columns if "__" in c]:
        w2.loc[late, c] = w2.loc[late, c] * 7 + 3   # change the future of episode 1
    X2 = build_features(w2)
    early = ~late
    pd.testing.assert_frame_equal(X1[early], X2[early])


def test_history_does_not_cross_episodes():
    w = fake_windows()
    X1 = build_features(w)
    w2 = w.copy()
    for c in [c for c in w2.columns if "__" in c]:
        w2.loc[w2.meta_episode == 0, c] = 999.0   # episode 0 completely different
    X2 = build_features(w2)
    pd.testing.assert_frame_equal(X1[w.meta_episode == 1], X2[w.meta_episode == 1])


def test_features_are_finite_and_named_by_origin():
    X = build_features(fake_windows())
    assert np.isfinite(X.to_numpy()).all()
    assert all(c.split(":")[0] in SERVICES + ["global"] for c in X.columns)
