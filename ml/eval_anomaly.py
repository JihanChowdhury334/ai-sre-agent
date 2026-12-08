"""Compare anomaly detectors with the existing Prometheus alert rules, on the same test episodes.

    python ml/eval_anomaly.py            # needs data/episodes and data/prom_alerts.parquet (ml/fetch_alerts.py)

Metrics (all on held-out test episodes):
  precision          of the windows a detector flagged, the share that really were incidents.
  recall             of the incident windows, the share the detector flagged.
  false alarms/hour  flagged healthy windows per hour of healthy time. Windows start every 15 s, so each
                     window stands for 15 s of new time: hours = healthy windows x 15 / 3600.
  detected           share of fault episodes where the detector flagged at least one window after the fault began.
  time to detect     seconds from fault start to the end of the first flagged window after it (15 s resolution).

Windows where the fault has started but been active for under 10 s are 'ambiguous': they are labelled
healthy but the fault is already there. They are left out of precision, recall and false alarms, and they
do count as an early detection.
"""
import json
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

ML = Path(__file__).resolve().parent
sys.path.insert(0, str(ML))
from anomaly import AutoencoderDetector, IsolationForestDetector  # noqa: E402
from dataset import DATA, load_windows  # noqa: E402
from features import build_features  # noqa: E402
from splits import episode_split  # noqa: E402

ROOT = ML.parent
STRIDE_S = 15


def detection_metrics(w: pd.DataFrame, flags: np.ndarray, scores: np.ndarray | None = None) -> dict:
    """All metrics for one detector's flags over the windows w (one boolean per row).

    If the detector also gives a continuous score, ROC-AUC says how well it RANKS incident windows above
    healthy ones, independent of where the threshold is. Low recall with high AUC means the threshold is
    the problem, not the model.
    """
    flags = np.asarray(flags, dtype=bool)
    inc = w["label_is_incident"].to_numpy()
    age = w["label_fault_age_s"].to_numpy()
    ambiguous = ~inc & (age > 0)
    clear = ~ambiguous
    tp = int((flags & inc & clear).sum())
    fp = int((flags & ~inc & clear).sum())
    fn = int((~flags & inc & clear).sum())
    normal = int((~inc & clear).sum())

    ttd, detected = [], 0
    fault_eps = w[w["meta_episode_fault"] != "none"]["meta_episode"].unique()
    for ep in fault_eps:
        m = (w["meta_episode"] == ep).to_numpy() & (age > 0)
        hits = age[m & flags]
        if len(hits):
            detected += 1
            ttd.append(float(hits.min()))
    auc = None
    if scores is not None and inc[clear].any() and (~inc[clear]).any():
        auc = float(roc_auc_score(inc[clear], np.asarray(scores)[clear]))
    return {
        "roc_auc": auc,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "false_alarms": fp,
        "healthy_hours": normal * STRIDE_S / 3600,
        "false_alarms_per_hour": fp / (normal * STRIDE_S / 3600) if normal else None,
        "fault_episodes": len(fault_eps),
        "detected_episodes": detected,
        "ttd_median_s": float(np.median(ttd)) if ttd else None,
        "ttd_p90_s": float(np.quantile(ttd, 0.9)) if ttd else None,
    }


def prometheus_flags(w: pd.DataFrame, path: Path = DATA / "prom_alerts.parquet") -> np.ndarray:
    alerts = pd.read_parquet(path)
    merged = w[["meta_episode", "meta_window"]].merge(alerts, on=["meta_episode", "meta_window"], how="left")
    if merged["alerts"].isna().any():
        raise RuntimeError("some windows have no cached alerts; run python ml/fetch_alerts.py")
    return (merged["alerts"] != "").to_numpy()


def fmt(v, kind):
    if v is None:
        return "-"
    return {"pct": f"{v:.1%}", "auc": f"{v:.3f}", "f1": f"{v:.1f}", "s": f"{v:.0f} s"}[kind]


def main() -> int:
    w = load_windows()
    X = build_features(w)
    train, test = episode_split(w)
    age = w["label_fault_age_s"].to_numpy()
    healthy_train = train & ~w["label_is_incident"].to_numpy() & ~(age > 0)
    wt = w[test].reset_index(drop=True)

    results = {}
    for det in (IsolationForestDetector(), AutoencoderDetector()):
        det.fit(X[healthy_train])
        results[det.name] = detection_metrics(wt, det.flag(X[test]), det.score(X[test]))
    # The autoencoder is the detector the hybrid router uses (ml/predict.py). The deployed copy is refit on
    # the healthy windows of ALL episodes, now that it has been evaluated.
    healthy_all = ~w["label_is_incident"].to_numpy() & ~(age > 0)
    (ROOT / "models").mkdir(exist_ok=True)
    joblib.dump(AutoencoderDetector().fit(X[healthy_all]), ROOT / "models" / "detector.joblib")
    try:
        results["Prometheus alert rules"] = detection_metrics(wt, prometheus_flags(w)[test])
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"(skipping the Prometheus rules comparison: {exc})")

    out = ROOT / "results" / "ml"
    out.mkdir(parents=True, exist_ok=True)
    (out / "anomaly.json").write_text(json.dumps(results, indent=1))
    n_test = wt.meta_episode.nunique()
    md = ["# Anomaly detection: is something wrong?", "",
          f"Test set: {n_test} held-out episodes, {len(wt)} windows. Detectors trained on "
          f"{int(healthy_train.sum())} healthy windows from the training episodes; threshold = the score that 1% of "
          "those healthy windows exceed. ROC-AUC ignores the threshold and measures ranking only (Prometheus rules "
          "are on/off, so they have none). One run, seed 0. Regenerate with `python ml/eval_anomaly.py`.", "",
          "| detector | ROC-AUC | precision | recall | false alarms / hour | fault episodes detected | median time to detect | p90 time to detect |",
          "|---|---|---|---|---|---|---|---|"]
    for name, r in results.items():
        md.append(f"| {name} | {fmt(r['roc_auc'], 'auc')} | {fmt(r['precision'], 'pct')} | {fmt(r['recall'], 'pct')} | {fmt(r['false_alarms_per_hour'], 'f1')} "
                  f"| {r['detected_episodes']}/{r['fault_episodes']} | {fmt(r['ttd_median_s'], 's')} | {fmt(r['ttd_p90_s'], 's')} |")
    (out / "anomaly.md").write_text("\n".join(md) + "\n")
    from tracking import log_run
    log_run("anomaly", params={"quantile": 0.99, "test_episodes": n_test, "healthy_train_windows": int(healthy_train.sum())},
            metrics={name.replace(" ", "_"): r for name, r in results.items()}, artifacts=[out / "anomaly.md"])
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
