"""Step 5 helpers: the routing rule and the confidence summary."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ml"))
from eval_unseen import confidence_summary, route  # noqa: E402


def _pred():
    return pd.DataFrame({"fault": ["db_slow", "none", "cpu_saturation", "db_slow"],
                         "fault_conf": [0.95, 0.99, 0.55, 0.9],
                         "service": ["users", "none", "orders", "users"],
                         "service_conf": [0.9, 0.9, 0.9, 0.9]})


def test_route_trusts_only_confident_fault_answers_on_flagged_windows():
    flags = np.array([True, True, True, False])
    assert list(route(_pred(), flags, 0.8)) == ["ml", "llm", "llm", "quiet"]


def test_confidence_summary_counts_confidently_wrong_and_routes():
    labels = pd.DataFrame({"label_is_incident": [True, True, True, False],
                           "label_fault_type": ["memory_leak"] * 3 + ["none"],
                           "label_faulty_service": ["users"] * 3 + ["none"],
                           "meta_episode": [1, 1, 1, 1]})
    s = confidence_summary(_pred(), labels, unseen="memory_leak", flags=np.array([True, True, True, True]))
    assert s["incident_windows"] == 3
    assert s["fault_accuracy"] == 0
    assert np.isclose(s["confidently_wrong_at_0.8"], 2 / 3)   # db_slow 0.95 and none 0.99
    assert np.isclose(s["said_none"], 1 / 3)
    assert np.isclose(s["route_ml_wrong"], 1 / 3)             # only the confident db_slow gets through
    assert np.isclose(s["route_llm"], 2 / 3)
