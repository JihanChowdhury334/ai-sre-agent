"""Abstaining on unseen faults: conformal sets, the distance check and how answers are scored."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ml"))
from eval_novelty import Distance, conformal_threshold, decide, prediction_sets, score  # noqa: E402


def test_conformal_threshold_is_the_finite_sample_quantile():
    scores = np.arange(1, 11) / 10          # 0.1 .. 1.0
    # n=10, alpha 0.1: k = ceil(11 * 0.9) = 10 -> the largest score
    assert conformal_threshold(scores, 0.1) == 1.0
    # alpha 0.5: k = ceil(11 * 0.5) = 6 -> the 6th smallest
    # alpha 0.05: k = ceil(11 * 0.95) = 11 > n -> keep every class
    assert conformal_threshold(scores, 0.05) == 1.0
    assert conformal_threshold(scores, 0.5) == 0.6
    assert conformal_threshold(np.array([]), 0.1) == 1.0


def test_prediction_sets_keep_every_class_within_the_threshold():
    p = pd.DataFrame({"a": [0.9, 0.5, 0.1], "b": [0.1, 0.45, 0.2], "none": [0.0, 0.05, 0.7]})
    assert prediction_sets(p, 0.6) == [["a"], ["a", "b"], ["none"]]
    assert prediction_sets(p, 0.05) == [[], [], []]   # empty set: abstain


def test_distance_is_small_near_training_data_and_large_far_from_it():
    rng = np.random.default_rng(0)
    ref = pd.DataFrame(rng.normal(size=(200, 3)), columns=["x", "y", "z"])
    ref["const"] = 1.0                                 # zero spread must not divide by zero
    near = pd.DataFrame([[0.0, 0.0, 0.0, 1.0]], columns=ref.columns)
    far = pd.DataFrame([[8.0, 8.0, 8.0, 1.0]], columns=ref.columns)
    d = Distance(ref, k=5)
    assert d(near)[0] < 1 < 5 < d(far)[0]


def test_each_rule_answers_or_abstains_and_scoring_counts_actions():
    p = pd.DataFrame({"cpu_saturation": [0.95, 0.85, 0.6], "none": [0.05, 0.15, 0.4]})
    d = decide(p, q=0.65, dist=np.array([1.0, 9.0, 1.0]), dist_limit=2.0)
    assert list(d["confidence"]) == ["cpu_saturation", "cpu_saturation", None]
    assert list(d["distance"]) == ["cpu_saturation", None, None]      # second window is far from training
    assert list(d["conformal"]) == ["cpu_saturation", "cpu_saturation", None]  # third: set {cpu, none}

    s = score(np.array(["cpu_saturation", "none", None], dtype=object),
              np.array(["memory_leak", "memory_leak", "memory_leak"]))
    assert s == {"used_right": 0.0, "used_wrong": 2 / 3, "acts_wrong": 1 / 3, "abstained": 1 / 3}
