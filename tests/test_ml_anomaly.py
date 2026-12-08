"""Anomaly detectors flag obvious outliers, and the detection metrics count the way the docstring says."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))

from anomaly import AutoencoderDetector, IsolationForestDetector  # noqa: E402
from eval_anomaly import detection_metrics  # noqa: E402


def blobs(n=400, seed=0):
    rng = np.random.default_rng(seed)
    normal = pd.DataFrame(rng.normal(0, 1, (n, 8)), columns=[f"f{i}" for i in range(8)])
    weird = pd.DataFrame(rng.normal(6, 1, (40, 8)), columns=normal.columns)
    return normal, weird


def test_detectors_flag_outliers_and_few_normals():
    normal, weird = blobs()
    fresh, _ = blobs(seed=1)
    for det in (IsolationForestDetector(), AutoencoderDetector(epochs=60)):
        det.fit(normal)
        assert det.flag(weird).mean() > 0.95, det.name
        assert det.flag(fresh).mean() < 0.1, det.name


def windows(fault_ages, incident):
    n = len(fault_ages)
    return pd.DataFrame({"meta_episode": [0] * n, "meta_episode_fault": ["memory_leak"] * n,
                         "label_fault_age_s": fault_ages, "label_is_incident": incident})


def test_metrics_count_precision_recall_false_alarms_and_time_to_detect():
    # ages -30, -15 healthy; 5 ambiguous; 20, 35 incident
    w = windows([-30.0, -15.0, 5.0, 20.0, 35.0], [False, False, False, True, True])
    m = detection_metrics(w, [True, False, False, False, True])
    assert m["precision"] == 0.5 and m["recall"] == 0.5
    assert m["false_alarms"] == 1
    assert m["false_alarms_per_hour"] == 1 / (2 * 15 / 3600)
    assert m["detected_episodes"] == 1 and m["ttd_median_s"] == 35.0


def test_flagging_an_ambiguous_window_is_an_early_detection_not_a_false_alarm():
    w = windows([-15.0, 5.0, 20.0], [False, False, True])
    m = detection_metrics(w, [False, True, False])
    assert m["false_alarms"] == 0 and m["ttd_median_s"] == 5.0 and m["recall"] == 0.0
