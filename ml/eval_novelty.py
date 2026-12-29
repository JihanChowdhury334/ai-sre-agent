"""Can the classifier say "I don't know" for a fault type it never saw? Three ways to abstain, compared.

    confidence  answer when the top probability is >= 0.8 (what the hybrid router uses today)
    conformal   split conformal prediction sets (alpha 0.1): answer only when the set holds exactly one fault
    distance    the confidence rule, plus: abstain when the window is far from every training incident
                (mean distance to its 5 nearest training incidents, in standardized features, above the 95th
                percentile seen on calibration incidents)

For each fault type F, the training episodes are every episode without F (as in eval_unseen.py). They are split
by episode into a fit part (75%) and a calibration part (25%). The model is fitted on the first; the conformal
threshold and the distance limit come from the second. Nothing is tuned on the left-out fault: alpha, the 0.8
cutoff, k and the percentile are fixed here in advance. As a reference, the same is done on the normal split,
where the test faults were seen in training.

    python ml/eval_novelty.py          # writes results/ml/novelty.json and novelty.md

Labels (label_fault_type, meta_episode_fault) are used only to split and to score, never as model inputs.
"""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.neighbors import NearestNeighbors

ML = Path(__file__).resolve().parent
sys.path.insert(0, str(ML))
from dataset import load_windows  # noqa: E402
from features import build_features  # noqa: E402
from splits import episode_split, leave_fault_out  # noqa: E402
from train_classifier import RootCauseClassifier  # noqa: E402
from eval_gate import supported  # noqa: E402
from predict import combine  # noqa: E402

ROOT = ML.parent
CONF = 0.8
ALPHA = 0.1
K = 5
PERCENTILE = 95
RULES = ("confidence", "conformal", "distance")
# With the evidence gate, scored like ml/eval_gate.py: the router's joint service+fault answer, right only when both are.
GATE_RULES = ("no gate", "gate", "gate + distance")
SEEDS = (1, 2, 3)  # calibration splits; the tables use the first, the range line uses all three


def conformal_threshold(scores: np.ndarray, alpha: float = ALPHA) -> float:
    """Split conformal quantile of nonconformity scores (1 - probability of the true class)."""
    n = len(scores)
    k = math.ceil((n + 1) * (1 - alpha))      # the k-th smallest score
    if n == 0 or k > n:
        return 1.0                            # too few calibration points: keep every class
    return float(np.sort(scores)[k - 1])


def prediction_sets(proba: pd.DataFrame, q: float) -> list[list[str]]:
    """Every class whose nonconformity 1 - p is within the threshold."""
    keep = (1 - proba.to_numpy()) <= q
    cols = list(proba.columns)
    return [[cols[j] for j in np.flatnonzero(row)] for row in keep]


class Distance:
    """Mean distance to the k nearest training incidents, in features standardized on those incidents."""

    def __init__(self, X_ref: pd.DataFrame, k: int = K):
        self.mean = X_ref.mean()
        self.std = X_ref.std().replace(0, 1).fillna(1)
        self.k = min(k, len(X_ref))
        self.nn = NearestNeighbors(n_neighbors=self.k).fit(self._z(X_ref))

    def _z(self, X: pd.DataFrame) -> np.ndarray:
        return ((X - self.mean) / self.std).fillna(0).to_numpy()

    def __call__(self, X: pd.DataFrame) -> np.ndarray:
        d, _ = self.nn.kneighbors(self._z(X))
        return d.mean(axis=1)


def decide(proba: pd.DataFrame, q: float, dist: np.ndarray, dist_limit: float) -> dict[str, np.ndarray]:
    """Per rule, the answer used for each window, or None when the model abstains."""
    top = proba.idxmax(axis=1).to_numpy()
    conf = proba.max(axis=1).to_numpy()
    sets = prediction_sets(proba, q)
    by_conf = np.where(conf >= CONF, top, None)
    return {
        "confidence": by_conf,
        "conformal": np.array([s[0] if len(s) == 1 else None for s in sets], dtype=object),
        "distance": np.where(dist <= dist_limit, by_conf, None),
        "_set_size": np.array([len(s) for s in sets]),
    }


def score(answers: np.ndarray, truth: np.ndarray) -> dict:
    used = np.array([a is not None for a in answers])
    right = used & (answers == truth)
    acts = used & ~right & (answers != "none")
    n = len(answers)
    return {"used_right": float(right.mean()) if n else None, "used_wrong": float((used & ~right).mean()) if n else None,
            "acts_wrong": float(acts.mean()) if n else None, "abstained": float((~used).mean()) if n else None}


def run_setting(X: pd.DataFrame, w: pd.DataFrame, tr: np.ndarray, te: np.ndarray, seed: int = SEEDS[0]) -> dict:
    inc = w["label_is_incident"].to_numpy()
    fit_part, cal_part = episode_split(w[tr], test_frac=0.25, seed=seed)
    tr_idx = np.flatnonzero(tr)
    fit = np.zeros(len(w), bool)
    cal = np.zeros(len(w), bool)
    fit[tr_idx[fit_part]] = True
    cal[tr_idx[cal_part]] = True

    clf = RootCauseClassifier().fit(X[fit], w[fit])
    cal_inc, test_inc = cal & inc, te & inc

    p_cal = clf.predict_proba(X[cal_inc])["fault"]
    truth_cal = w.loc[cal_inc, "label_fault_type"].to_numpy()
    p_true = np.array([p_cal.iloc[i].get(t, 0.0) for i, t in enumerate(truth_cal)])
    q = conformal_threshold(1 - p_true)

    dist = Distance(X[fit & inc])
    limit = float(np.percentile(dist(X[cal_inc]), PERCENTILE))

    p_test = clf.predict_proba(X[test_inc])["fault"]
    d = decide(p_test, q, dist(X[test_inc]), limit)
    truth = w.loc[test_inc, "label_fault_type"].to_numpy()
    out = {"incident_windows": int(test_inc.sum()), "conformal_q": q, "distance_limit": limit,
           "mean_set_size": float(d["_set_size"].mean()) if len(truth) else None,
           "set_covers_truth": float(np.mean([t in s for t, s in zip(truth, prediction_sets(p_test, q))])) if len(truth) else None}
    for r in RULES:
        out[r] = score(d[r], truth)

    # The gate needs every window of the test episodes (deploys are counted from the episode start).
    p_all = clf.predict_proba(X[te])
    answers = [combine(ps, pf) for ps, pf in zip(p_all["service"].to_dict("records"), p_all["fault"].to_dict("records"))]
    ok = supported(w[te], answers)
    keep = inc[te]
    a = pd.DataFrame(answers)[keep]
    ok = ok[keep]
    used = (a["confidence"] >= CONF).to_numpy()
    near = dist(X[test_inc]) <= limit
    right = ((a["fault"].to_numpy() == truth) & (a["service"].to_numpy() == w.loc[test_inc, "label_faulty_service"].to_numpy()))
    acts = a["fault"].to_numpy() != "none"
    for name, u in (("no gate", used), ("gate", used & ok), ("gate + distance", used & ok & near)):
        out[name] = {"used_right": float((u & right).mean()), "used_wrong": float((u & ~right).mean()),
                     "acts_wrong": float((u & ~right & acts).mean()), "abstained": float((~u).mean())}
    return out


def pool(unseen: dict, rules=RULES) -> dict:
    tot = sum(u["incident_windows"] for u in unseen.values())
    return {r: {k: sum(u[r][k] * u["incident_windows"] for u in unseen.values()) / tot
                for k in ("used_wrong", "acts_wrong", "abstained")} for r in rules}


def fmt(v):
    return "-" if v is None else f"{v:.0%}"


def main() -> int:
    w = load_windows()
    X = build_features(w)
    train, test = episode_split(w)
    seen = run_setting(X, w, train, test)
    unseen = {}
    for fault in sorted(f for f in w["meta_episode_fault"].unique() if f != "none"):
        tr, te = leave_fault_out(w, fault)
        unseen[fault] = run_setting(X, w, tr, te)

    tot = sum(r["incident_windows"] for r in unseen.values())
    pooled = pool(unseen)
    # The same with other calibration splits, to see how much the result depends on the split.
    by_seed = {SEEDS[0]: {"pooled": pooled, "seen": {r: seen[r] for r in RULES},
                          "gate_pooled": pool(unseen, GATE_RULES), "gate_seen": {r: seen[r] for r in GATE_RULES}}}
    for sd in SEEDS[1:]:
        u = {f: run_setting(X, w, *leave_fault_out(w, f), seed=sd) for f in unseen}
        s = run_setting(X, w, train, test, seed=sd)
        by_seed[sd] = {"pooled": pool(u), "seen": {r: s[r] for r in RULES},
                       "gate_pooled": pool(u, GATE_RULES), "gate_seen": {r: s[r] for r in GATE_RULES}}

    out = ROOT / "results" / "ml"
    out.mkdir(parents=True, exist_ok=True)
    (out / "novelty.json").write_text(json.dumps({"seen": seen, "unseen": unseen, "unseen_pooled": pooled, "by_seed": by_seed,
                                                  "settings": {"conf": CONF, "alpha": ALPHA, "k": K,
                                                               "percentile": PERCENTILE}}, indent=1))
    md = ["# Saying \"I don't know\" on unseen faults: confidence vs conformal vs distance", "",
          f"Data: {w['meta_episode'].nunique()} synthetic episodes. Each fault type is left out of training in turn; every "
          "answer on it is wrong, so the best a rule can do is abstain. Settings fixed in advance: confidence >= "
          f"{CONF}, conformal alpha {ALPHA}, distance = mean to {K} nearest training incidents, limit at the "
          f"{PERCENTILE}th percentile of calibration incidents. One run. Regenerate with `python ml/eval_novelty.py`.", "",
          "No evidence gate here: this is the classifier alone. 'Wrong answer used' counts any accepted answer, "
          "'would act' leaves out the answer 'none' (no action).", "",
          "| left-out fault | windows | wrong answer used: confidence | conformal | distance | would act: confidence | conformal | distance |",
          "|---|---|---|---|---|---|---|---|"]
    for f, u in unseen.items():
        md.append(f"| {f} | {u['incident_windows']} | " + " | ".join(fmt(u[r]["used_wrong"]) for r in RULES) + " | "
                  + " | ".join(fmt(u[r]["acts_wrong"]) for r in RULES) + " |")
    md.append(f"| **all six** | {tot} | " + " | ".join(f"**{fmt(pooled[r]['used_wrong'])}**" for r in RULES) + " | "
              + " | ".join(f"**{fmt(pooled[r]['acts_wrong'])}**" for r in RULES) + " |")
    def rng(key, r, part="pooled"):
        v = [by_seed[sd][part][r][key] for sd in SEEDS]
        return f"{min(v):.0%}-{max(v):.0%}"
    md += ["", f"Over {len(SEEDS)} calibration splits, wrong answer used (all six): "
           + ", ".join(f"{r} {rng('used_wrong', r)}" for r in RULES) + "; would act: "
           + ", ".join(f"{r} {rng('acts_wrong', r)}" for r in RULES) + "; seen faults answered right: "
           + ", ".join(f"{r} {rng('used_right', r, 'seen')}" for r in RULES) + "."]
    md += ["", "## What each rule costs on faults it has seen", "",
           f"Normal split, {seen['incident_windows']} test incident windows:", "",
           "| | confidence | conformal | distance |", "|---|---|---|---|"]
    for k, name in (("used_right", "answered, right"), ("used_wrong", "answered, wrong"), ("abstained", "abstained (goes to the LLM)")):
        md.append(f"| {name} | " + " | ".join(fmt(seen[r][k]) for r in RULES) + " |")
    md += ["", f"Conformal sets on seen faults hold the true fault in {fmt(seen['set_covers_truth'])} of windows "
               f"(target {1 - ALPHA:.0%}), mean set size {seen['mean_set_size']:.2f}.", ""]
    gp = pool(unseen, GATE_RULES)
    md += ["## Together with the evidence gate", "",
           "The router's real answer is a service and a fault, used at joint confidence >= "
           f"{CONF}; it counts as right only when both are right (as in gate.md). Same models and limits as above.", "",
           "| | no gate | gate | gate + distance |", "|---|---|---|---|",
           "| unseen faults: wrong answer used | " + " | ".join(fmt(gp[r]["used_wrong"]) for r in GATE_RULES) + " |",
           "| unseen faults: would act on it | " + " | ".join(fmt(gp[r]["acts_wrong"]) for r in GATE_RULES) + " |",
           "| seen faults: answered by ML, right | " + " | ".join(fmt(seen[r]["used_right"]) for r in GATE_RULES) + " |",
           "| seen faults: answered by ML, wrong | " + " | ".join(f"{seen[r]['used_wrong']:.1%}" for r in GATE_RULES) + " |",
           "| seen faults: sent to the LLM | " + " | ".join(fmt(seen[r]["abstained"]) for r in GATE_RULES) + " |", "",
           f"Over {len(SEEDS)} calibration splits: unseen wrong answer used "
           + ", ".join(f"{r} {rng('used_wrong', r, 'gate_pooled')}" for r in GATE_RULES) + "; seen faults answered right "
           + ", ".join(f"{r} {rng('used_right', r, 'gate_seen')}" for r in GATE_RULES) + ".", ""]
    (out / "novelty.md").write_text("\n".join(md))
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
