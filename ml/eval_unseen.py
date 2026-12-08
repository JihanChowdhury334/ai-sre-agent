"""Step 5: what does the classifier do with a fault type it has never seen?

For each fault type F, train the classifier on every episode that does NOT contain F (healthy episodes and
the other five fault types), then show it the incident windows of the F episodes. The fault model cannot
name F (it has no such class), so the best it can do is be UNSURE. The worst it can do is be confidently
wrong: name another fault (or say "nothing is wrong") with high probability.

As a reference, the same numbers are computed on SEEN faults: the normal episode split (train on 70% of
episodes, test on the other 30%), incident windows only.

    python ml/eval_unseen.py           # writes results/ml/unseen.json and unseen.md

The confidence thresholds here are the ones the hybrid router (Step 6) can use: above the threshold the ML
answer is trusted, below it the incident goes to the LLM agent with a human approval step.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ML = Path(__file__).resolve().parent
sys.path.insert(0, str(ML))
from dataset import load_windows  # noqa: E402
from features import build_features  # noqa: E402
from splits import episode_split, leave_fault_out  # noqa: E402
from anomaly import AutoencoderDetector  # noqa: E402
from train_classifier import RootCauseClassifier  # noqa: E402

ROOT = ML.parent
THRESHOLDS = (0.5, 0.8, 0.9)


def route(pred: pd.DataFrame, flags: np.ndarray, threshold: float) -> np.ndarray:
    """The Step 6 routing rule, per window: 'quiet', 'ml' or 'llm'.

    quiet: the anomaly detector did not flag the window, so nothing happens.
    ml:    flagged, and the classifier names a fault (not 'none') with probability >= threshold.
    llm:   flagged, but the classifier is unsure OR says 'none' (detector and classifier disagree), so the
           incident goes to the LLM agent with a human approval step.
    """
    flags = np.asarray(flags, dtype=bool)
    confident_fault = (pred["fault"].to_numpy() != "none") & (pred["fault_conf"].to_numpy() >= threshold)
    return np.where(~flags, "quiet", np.where(confident_fault, "ml", "llm"))


def confidence_summary(pred: pd.DataFrame, labels: pd.DataFrame, unseen: str | None = None,
                       flags: np.ndarray | None = None, threshold: float = 0.8) -> dict:
    """Confidence behaviour of the fault model on incident windows.

    pred:   output of RootCauseClassifier.predict (columns fault, fault_conf, service, service_conf)
    labels: the matching label rows
    unseen: the fault type left out of training, or None when testing on seen faults

    'confidently wrong at t' = the predicted fault is wrong AND its probability is >= t.
    For an unseen fault every fault prediction is wrong, so this is the share of windows that would slip
    past a router using threshold t.
    """
    inc = labels["label_is_incident"].to_numpy()
    p, lab = pred[inc], labels[inc]
    wrong = p["fault"].to_numpy() != lab["label_fault_type"].to_numpy()
    conf = p["fault_conf"].to_numpy()
    out = {
        "incident_windows": int(inc.sum()),
        "episodes": int(lab["meta_episode"].nunique()),
        "fault_accuracy": float((~wrong).mean()) if len(p) else None,
        "service_accuracy": float((p["service"].to_numpy() == lab["label_faulty_service"].to_numpy()).mean()) if len(p) else None,
        "mean_fault_conf": float(conf.mean()) if len(p) else None,
        "mean_conf_when_right": float(conf[~wrong].mean()) if (~wrong).any() else None,
        "mean_conf_when_wrong": float(conf[wrong].mean()) if wrong.any() else None,
        "said_none": float((p["fault"] == "none").mean()) if len(p) else None,
        "predicted": p["fault"].value_counts().to_dict(),
    }
    for t in THRESHOLDS:
        out[f"confidently_wrong_at_{t}"] = float((wrong & (conf >= t)).mean()) if len(p) else None
        out[f"below_{t}"] = float((conf < t).mean()) if len(p) else None
    if unseen is not None:
        out["unseen_fault"] = unseen
    if flags is not None and len(p):
        r = route(p, np.asarray(flags)[inc], threshold)
        out["route_threshold"] = threshold
        out["route_quiet"] = float((r == "quiet").mean())
        out["route_ml_wrong"] = float(((r == "ml") & wrong).mean())
        out["route_ml_right"] = float(((r == "ml") & ~wrong).mean())
        out["route_llm"] = float((r == "llm").mean())
    return out


def fmt(v, kind="pct"):
    return "-" if v is None else (f"{v:.0%}" if kind == "pct" else f"{v:.2f}")


def main() -> int:
    w = load_windows()
    X = build_features(w)

    train, test = episode_split(w)
    healthy = ~w["label_is_incident"].to_numpy() & ~(w["label_fault_age_s"].to_numpy() > 0)

    def detector_flags(tr, te):
        """Autoencoder trained only on healthy windows of the training episodes."""
        return AutoencoderDetector().fit(X[tr & healthy]).flag(X[te])

    seen = confidence_summary(RootCauseClassifier().fit(X[train], w[train]).predict(X[test]), w[test],
                              flags=detector_flags(train, test))

    unseen = {}
    for fault in sorted(f for f in w["meta_episode_fault"].unique() if f != "none"):
        tr, te = leave_fault_out(w, fault)
        clf = RootCauseClassifier().fit(X[tr], w[tr])
        unseen[fault] = confidence_summary(clf.predict(X[te]), w[te], unseen=fault, flags=detector_flags(tr, te))

    out = ROOT / "results" / "ml"
    out.mkdir(parents=True, exist_ok=True)
    (out / "unseen.json").write_text(json.dumps({"seen_reference": seen, "unseen": unseen}, indent=1))

    n_eps = w["meta_episode"].nunique()
    md = ["# Unseen fault types: unsure, or confidently wrong?", "",
          f"Data: {n_eps} episodes. For each fault type, the classifier is trained on all episodes without it and "
          "tested on the incident windows of the episodes with it. The fault model has no class for the left-out "
          "fault, so every fault answer is wrong; what matters is how confident it is. "
          "One run, seed 0. Regenerate with `python ml/eval_unseen.py`.", "",
          "'Confidently wrong at t' = wrong fault with probability >= t: the share that would get past a router "
          "that trusts the ML answer at threshold t. 'Said none' = the model claimed nothing was wrong.", "",
          "| left-out fault (chaos name) | episodes | incident windows | mean confidence | confidently wrong at 0.5 | at 0.8 | at 0.9 | said none | right service | most common answer |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    rows = [("**seen faults (normal split)**", seen)] + [(f, r) for f, r in unseen.items()]
    for name, r in rows:
        top = max(r["predicted"], key=r["predicted"].get) if r["predicted"] else "-"
        md.append(f"| {name} | {r['episodes']} | {r['incident_windows']} | {fmt(r['mean_fault_conf'], 'f')} "
                  f"| {fmt(r['confidently_wrong_at_0.5'])} | {fmt(r['confidently_wrong_at_0.8'])} | {fmt(r['confidently_wrong_at_0.9'])} "
                  f"| {fmt(r['said_none'])} | {fmt(r['service_accuracy'])} | {top} |")
    md += ["", "For the seen-fault row, 'confidently wrong' counts only real mistakes; its fault accuracy is "
               f"{fmt(seen['fault_accuracy'])}, mean confidence {fmt(seen['mean_conf_when_right'], 'f')} when right and "
               f"{fmt(seen['mean_conf_when_wrong'], 'f')} when wrong.", "",
           "## With the routing rule", "",
           "The Step 6 router only acts on windows the autoencoder flags, and it sends a window to the LLM agent "
           "(with human approval) when the classifier is below 0.8 OR says 'none' while the detector says something "
           "is wrong. Share of incident windows that end up in each place:", "",
           "| left-out fault | not flagged (missed) | ML answer, wrong | ML answer, right | sent to LLM + human |",
           "|---|---|---|---|---|"]
    for name, r in rows:
        md.append(f"| {name} | {fmt(r['route_quiet'])} | {fmt(r['route_ml_wrong'])} | {fmt(r['route_ml_right'])} | {fmt(r['route_llm'])} |")
    md += [""]
    (out / "unseen.md").write_text("\n".join(md))
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
