"""Root-cause classifier: given one window's features, which service is broken and what kind of fault is it?

Two XGBoost models (gradient-boosted decision trees), trained on the same features:
  - service model: users / orders / payments / postgres / none
  - fault model:   memory_leak / cpu_saturation / db_connection_leak / db_slow / bad_deploy / service_down / none

'none' is a real class: most windows are healthy, and a model that can say "nothing is wrong" is safer than
one that must always blame something.

    python ml/train_classifier.py                   # train on 70% of episodes, report on the other 30%
    python ml/train_classifier.py --data data --out results/ml

Writes models/classifier.joblib and results/ml/classifier.md (+ confusion matrix plot).
"""
import argparse
import json
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score
from xgboost import XGBClassifier

ML = Path(__file__).resolve().parent
sys.path.insert(0, str(ML))
from dataset import DATA, load_windows  # noqa: E402
from features import build_features  # noqa: E402
from splits import episode_split  # noqa: E402

ROOT = ML.parent
TARGETS = {"service": "label_faulty_service", "fault": "label_fault_type"}
PARAMS = dict(n_estimators=300, max_depth=4, learning_rate=0.1, subsample=0.8, colsample_bytree=0.8,
              tree_method="hist", random_state=0, n_jobs=4)


class RootCauseClassifier:
    """Both models plus the class names, in one object that can be saved and loaded."""

    def __init__(self, params: dict | None = None):
        self.params = params or PARAMS
        self.models: dict[str, XGBClassifier] = {}
        self.classes: dict[str, list[str]] = {}
        self.features: list[str] = []

    def fit(self, X: pd.DataFrame, labels: pd.DataFrame) -> "RootCauseClassifier":
        self.features = list(X.columns)
        for name, col in TARGETS.items():
            classes = sorted(labels[col].unique())
            y = labels[col].map({c: k for k, c in enumerate(classes)})
            self.models[name] = XGBClassifier(**self.params).fit(X, y)
            self.classes[name] = classes
        return self

    def predict_proba(self, X: pd.DataFrame) -> dict[str, pd.DataFrame]:
        """Per target: one column per class, rows sum to 1."""
        X = X[self.features]
        return {name: pd.DataFrame(m.predict_proba(X), columns=self.classes[name], index=X.index)
                for name, m in self.models.items()}

    def predict(self, X: pd.DataFrame) -> pd.DataFrame:
        """Most likely class per target, plus its probability (the model's confidence)."""
        out = {}
        for name, p in self.predict_proba(X).items():
            out[name] = p.idxmax(axis=1)
            out[f"{name}_conf"] = p.max(axis=1)
        return pd.DataFrame(out)

    def top_features(self, name: str, k: int = 15) -> pd.Series:
        """Features ranked by 'gain': how much the splits on a feature improved the model, on average."""
        gain = self.models[name].get_booster().get_score(importance_type="gain")
        s = pd.Series({self.features[int(f[1:])] if f.startswith("f") and f[1:].isdigit() else f: v for f, v in gain.items()})
        return (s / s.sum()).sort_values(ascending=False).head(k)


def evaluate(clf: RootCauseClassifier, X: pd.DataFrame, labels: pd.DataFrame) -> dict:
    pred = clf.predict(X)
    out = {}
    for name, col in TARGETS.items():
        y, p = labels[col].to_numpy(), pred[name].to_numpy()
        inc = labels["label_is_incident"].to_numpy()
        out[name] = {
            "accuracy_all_windows": float(accuracy_score(y, p)),
            "macro_f1_all_windows": float(f1_score(y, p, average="macro")),
            "accuracy_incident_windows": float(accuracy_score(y[inc], p[inc])) if inc.any() else None,
            "labels": sorted(set(y) | set(p)),
            "confusion": confusion_matrix(y, p, labels=sorted(set(y) | set(p))).tolist(),
        }
    inc = labels["label_is_incident"].to_numpy()
    both = (pred["service"].to_numpy() == labels[TARGETS["service"]].to_numpy()) & \
           (pred["fault"].to_numpy() == labels[TARGETS["fault"]].to_numpy())
    out["both_correct_incident_windows"] = float(both[inc].mean()) if inc.any() else None
    out["both_correct_all_windows"] = float(both.mean())
    return out


def confusion_md(m: dict) -> list[str]:
    labs = m["labels"]
    lines = ["| true \\ predicted | " + " | ".join(labs) + " |", "|---|" + "---|" * len(labs)]
    for lab, row in zip(labs, m["confusion"]):
        lines.append(f"| **{lab}** | " + " | ".join(str(v) for v in row) + " |")
    return lines


def plot_confusion(m: dict, title: str, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cm = np.array(m["confusion"], dtype=float)
    norm = cm / np.maximum(cm.sum(axis=1, keepdims=True), 1)
    fig, ax = plt.subplots(figsize=(7, 6))
    ax.imshow(norm, cmap="Blues", vmin=0, vmax=1)
    ax.set_xticks(range(len(m["labels"])), m["labels"], rotation=45, ha="right")
    ax.set_yticks(range(len(m["labels"])), m["labels"])
    for i in range(len(cm)):
        for j in range(len(cm)):
            if cm[i, j]:
                ax.text(j, i, int(cm[i, j]), ha="center", va="center", color="white" if norm[i, j] > 0.5 else "black", fontsize=8)
    ax.set_xlabel("predicted")
    ax.set_ylabel("true")
    ax.set_title(title)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(DATA))
    ap.add_argument("--out", default=str(ROOT / "results" / "ml"))
    ap.add_argument("--model", default=str(ROOT / "models" / "classifier.joblib"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--min-fault-acc", type=float, default=0, help="exit 1 if fault accuracy (all test windows) is below this (CI gate)")
    ap.add_argument("--min-service-acc", type=float, default=0, help="the same for the service model")
    args = ap.parse_args()

    w = load_windows(args.data)
    X = build_features(w)
    train, test = episode_split(w, seed=args.seed)
    # Use the class through its module name so the saved model can be loaded from other scripts
    # (run as a script, this file is '__main__', and pickle would record that name).
    import train_classifier
    clf = train_classifier.RootCauseClassifier().fit(X[train], w[train])
    res = evaluate(clf, X[test], w[test])
    n_eps = w.groupby("meta_episode").ngroups
    res["data"] = {"episodes": n_eps, "windows": len(w), "train_windows": int(train.sum()), "test_windows": int(test.sum()),
                   "train_episodes": int(w[train].meta_episode.nunique()), "test_episodes": int(w[test].meta_episode.nunique()),
                   "features": X.shape[1]}

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "classifier.json").write_text(json.dumps(res, indent=1))
    plot_confusion(res["fault"], "Fault type (test episodes, row-normalized)", out / "confusion_fault.png")
    plot_confusion(res["service"], "Faulty service (test episodes, row-normalized)", out / "confusion_service.png")

    d = res["data"]
    md = ["# Root-cause classifier (XGBoost)", "",
          f"Data: {d['episodes']} episodes, {d['windows']} windows, {d['features']} features. "
          f"Split by episode: {d['train_episodes']} train / {d['test_episodes']} test episodes "
          f"({d['train_windows']} / {d['test_windows']} windows). One training run, seed {args.seed}.", "",
          "Regenerate with `python ml/train_classifier.py`. The numbers below are from the model trained on the "
          "train episodes only; the saved model (models/classifier.joblib) is then refit on all episodes.", "",
          "| target | accuracy (all test windows) | macro-F1 (all test windows) | accuracy (incident windows only) |",
          "|---|---|---|---|"]
    for name in TARGETS:
        m = res[name]
        md.append(f"| {name} | {m['accuracy_all_windows']:.1%} | {m['macro_f1_all_windows']:.3f} | {m['accuracy_incident_windows']:.1%} |")
    md += ["", f"Both service and fault type right: {res['both_correct_incident_windows']:.1%} of incident windows, "
               f"{res['both_correct_all_windows']:.1%} of all test windows.", ""]
    for name in TARGETS:
        md += [f"## Confusion matrix: {name}", "", "Rows are the truth, columns what the model said. Counts are test windows.", ""]
        md += confusion_md(res[name]) + ["", f"## Top features: {name}", "", "| feature | share of total gain |", "|---|---|"]
        md += [f"| `{f}` | {v:.1%} |" for f, v in clf.top_features(name).items()] + [""]
    (out / "classifier.md").write_text("\n".join(md))
    print("\n".join(md[:12]))

    # The model that gets deployed: same settings, refit on every episode now that it has been evaluated.
    final = train_classifier.RootCauseClassifier().fit(X, w)
    Path(args.model).parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(final, args.model)

    from tracking import log_run
    log_run("classifier", params={**PARAMS, "data": args.data, "split_seed": args.seed, **{f"n_{k}": v for k, v in d.items()}},
            metrics={k: res[k] for k in ("service", "fault", "both_correct_incident_windows", "both_correct_all_windows")},
            artifacts=[out / "classifier.md", out / "confusion_fault.png", out / "confusion_service.png", Path(args.model)])

    failed = [f"{name} accuracy {res[name]['accuracy_all_windows']:.1%} < {floor:.1%}"
              for name, floor in (("fault", args.min_fault_acc), ("service", args.min_service_acc))
              if res[name]["accuracy_all_windows"] < floor]
    if failed:
        print("FAIL (accuracy gate): " + "; ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
