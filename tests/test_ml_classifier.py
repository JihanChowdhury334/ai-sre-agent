"""Episode splits keep episodes whole; the classifier trains, predicts and learns an obvious signal."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))
sys.path.insert(0, str(ROOT / "tests"))

from features import build_features  # noqa: E402
from splits import episode_split, leave_fault_out  # noqa: E402
from test_ml_features import fake_windows  # noqa: E402
from train_classifier import RootCauseClassifier, evaluate  # noqa: E402

FAULTS = ["memory_leak", "cpu_saturation", "none"]


def labelled(episodes: int = 30):
    """Fake windows where the fault is plainly visible: memory leak -> orders RSS up, CPU -> payments CPU up."""
    w = fake_windows(episodes=episodes)
    w["meta_episode_fault"] = [FAULTS[e % 3] for e in w.meta_episode]
    inc = w.meta_window >= 5
    for fault, svc, col, val in [("memory_leak", "orders", "orders__rss_mb", 600.0), ("cpu_saturation", "payments", "payments__cpu", 3.0)]:
        m = (w.meta_episode_fault == fault) & inc
        w.loc[m, col] = val
        w.loc[m, "label_faulty_service"] = svc
        w.loc[m, "label_fault_type"] = fault
    normal = ~inc | (w.meta_episode_fault == "none")
    w.loc[normal, ["label_faulty_service", "label_fault_type"]] = "none"
    w["label_is_incident"] = ~normal
    return w


def test_episode_split_keeps_episodes_whole_and_covers_every_fault():
    w = labelled()
    train, test = episode_split(w)
    assert not set(w[train].meta_episode) & set(w[test].meta_episode)
    assert set(w[test].meta_episode_fault) == set(FAULTS)
    assert 0.2 < test.mean() < 0.4


def test_leave_fault_out_holds_out_exactly_that_fault():
    w = labelled()
    train, test = leave_fault_out(w, "cpu_saturation")
    assert set(w[test].meta_episode_fault) == {"cpu_saturation"}
    assert "cpu_saturation" not in set(w[train].meta_episode_fault)


def test_classifier_learns_an_obvious_signal():
    w = labelled()
    X = build_features(w)
    train, test = episode_split(w)
    clf = RootCauseClassifier().fit(X[train], w[train])
    res = evaluate(clf, X[test], w[test])
    assert res["fault"]["accuracy_incident_windows"] > 0.9
    assert res["service"]["accuracy_incident_windows"] > 0.9
    pred = clf.predict(X[test])
    assert ((pred.fault_conf > 0) & (pred.fault_conf <= 1)).all()
    probs = clf.predict_proba(X[test])["fault"]
    assert np.allclose(probs.sum(axis=1), 1)
    assert len(clf.top_features("fault", 5)) == 5
