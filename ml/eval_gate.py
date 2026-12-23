"""Does the evidence gate stop the router from acting on a confident but wrong ML answer?

Same setup as eval_unseen.py: for each fault type, train the classifier without it and show it the incident
windows of the episodes that have it. The router's rule is compared with and without the evidence gate
(agent/sre_agent/evidence.py): with it, a confident answer is used only if the telemetry supports that same
fault in that same service, otherwise the incident goes to the LLM agent.

The cost side is the normal episode split: how many RIGHT answers does the gate also send to the LLM?

    python ml/eval_gate.py             # writes results/ml/gate.json and gate.md
    python ml/eval_gate.py --train     # cost on the training episodes only, for choosing the limits

The gate's limits come from dev scenarios and the agent's documented healthy ranges, not from these test episodes.
The detector flag is not used: every incident window counts, as if the incident had already been raised.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ML = Path(__file__).resolve().parent
ROOT = ML.parent
sys.path[:0] = [str(ML), str(ROOT / "agent")]
from dataset import SERVICES, load_windows  # noqa: E402
from features import build_features  # noqa: E402
from predict import combine  # noqa: E402
from splits import episode_split, leave_fault_out  # noqa: E402
from train_classifier import RootCauseClassifier  # noqa: E402

from sre_agent import evidence  # noqa: E402

THRESHOLD = 0.8


def readings_from_window(row: pd.Series, deploys_so_far: dict[str, int]) -> dict[str, evidence.Reading]:
    """One recorded 30 s window in the shape the agent's gate reads live."""
    out = {}
    for s in SERVICES:
        v = lambda name: 0.0 if pd.isna(row[f"{s}__{name}"]) else float(row[f"{s}__{name}"])  # noqa: E731
        calls = {t: (v(f"call_{t}_ok_rps"), v(f"call_{t}_error_rps"))
                 for t in SERVICES if f"{s}__call_{t}_ok_rps" in row.index}
        metrics = {
            "error_rate_5xx": v("err_rps") / v("rps") if v("rps") else 0.0,
            "cpu_cores_used": v("cpu"), "memory_rss_mb": v("rss_mb"), "memory_growth_mb_per_min": v("rss_slope_mb_min"),
            "db_pool": {"in_use": v("pool_in_use"), "max": v("pool_max"), "waiting": v("pool_waiting")},
            "downstream_calls": {t: {"error_rate": bad / (ok + bad) if ok + bad else 0.0} for t, (ok, bad) in calls.items()},
        }
        out[s] = evidence.Reading(
            health={"status": "up" if v("up") else "scrape failed"}, metrics=metrics,
            deploys=[{"version": "a new version"}] * deploys_so_far[s], slow_queries=int(v("log_slow_query")))
    return out


def supported(w: pd.DataFrame, answers: list[dict]) -> np.ndarray:
    """Per row of w: does the telemetry support the model's answer?"""
    deploys = w.groupby("meta_episode")[[f"{s}__deploys" for s in SERVICES]].cumsum()
    ok = []
    for (i, row), a in zip(w.iterrows(), answers):
        found = evidence.signals(readings_from_window(row, {s: int(deploys.at[i, f"{s}__deploys"]) for s in SERVICES}))
        ok.append(evidence.supports_diagnosis(found, a["service"], a["fault"]))
    return np.array(ok, dtype=bool)


def evaluate(clf: RootCauseClassifier, X: pd.DataFrame, w: pd.DataFrame) -> dict:
    """Share of incident windows the router answers itself, right and wrong, with and without the gate."""
    p = clf.predict_proba(X)
    answers = [combine(ps, pf) for ps, pf in zip(p["service"].to_dict("records"), p["fault"].to_dict("records"))]
    ok = supported(w, answers)
    a = pd.DataFrame(answers, index=w.index)
    inc = w["label_is_incident"].to_numpy()
    # A confident 'none' already goes to the LLM when the detector disagrees; here it is counted as an answer.
    used = (a["confidence"] >= THRESHOLD).to_numpy()
    right = ((a["fault"] == w["label_fault_type"]) & (a["service"] == w["label_faulty_service"])).to_numpy()
    share = lambda mask: float(mask[inc].mean())  # noqa: E731
    lost = w["label_fault_type"][inc & used & right & ~ok].value_counts().to_dict()
    return {"right_answers_lost_by_fault": lost, "episodes": int(w[inc]["meta_episode"].nunique()), "incident_windows": int(inc.sum()),
            "wrong_before": share(used & ~right), "wrong_after": share(used & ok & ~right),
            "right_before": share(used & right), "right_after": share(used & ok & right),
            "acted_wrong_before": share(used & ~right & (a["fault"] != "none").to_numpy()),
            "acted_wrong_after": share(used & ok & ~right & (a["fault"] != "none").to_numpy())}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", action="store_true")
    args = ap.parse_args()
    w = load_windows()
    X = build_features(w)
    train, test = episode_split(w)
    clf = RootCauseClassifier().fit(X[train], w[train])
    if args.train:
        print(json.dumps(evaluate(clf, X[train], w[train]), indent=1))
        return 0
    seen = evaluate(clf, X[test], w[test])
    unseen = {}
    for fault in sorted(f for f in w["meta_episode_fault"].unique() if f != "none"):
        tr, te = leave_fault_out(w, fault)
        unseen[fault] = evaluate(RootCauseClassifier().fit(X[tr], w[tr]), X[te], w[te])

    pct = lambda v: f"{v:.0%}"  # noqa: E731
    n = sum(r["incident_windows"] for r in unseen.values())
    mean = {k: sum(r[k] * r["incident_windows"] for r in unseen.values()) / n
            for k in ("wrong_before", "wrong_after", "acted_wrong_before", "acted_wrong_after")}
    md = ["# The evidence gate on faults the classifier never saw", "",
          f"Data: {w['meta_episode'].nunique()} synthetic episodes. Each fault type is left out of training in turn, so every ML "
          "answer on it is wrong. The share of incident windows where the router would use that wrong answer "
          f"(confidence >= {THRESHOLD}), without and with the evidence gate. One run, seed 0. "
          "Regenerate with `python ml/eval_gate.py`.", "",
          "'Would act' leaves out the answer 'none', which takes no action.", "",
          "| left-out fault | incident windows | wrong answer used, no gate | with gate | would act on it, no gate | with gate |",
          "|---|---|---|---|---|---|"]
    for f, r in unseen.items():
        md.append(f"| {f} | {r['incident_windows']} | {pct(r['wrong_before'])} | {pct(r['wrong_after'])} "
                  f"| {pct(r['acted_wrong_before'])} | {pct(r['acted_wrong_after'])} |")
    md += [f"| **all six** | {n} | **{pct(mean['wrong_before'])}** | **{pct(mean['wrong_after'])}** "
           f"| **{pct(mean['acted_wrong_before'])}** | **{pct(mean['acted_wrong_after'])}** |", "",
           "## What it costs on faults it has seen", "",
           f"Normal split, {seen['episodes']} test episodes, {seen['incident_windows']} incident windows:", "",
           "| | no gate | with gate |", "|---|---|---|",
           f"| answered by ML, right | {pct(seen['right_before'])} | {pct(seen['right_after'])} |",
           f"| answered by ML, wrong | {seen['wrong_before']:.1%} | {seen['wrong_after']:.1%} |",
           f"| sent to the LLM | {pct(1 - seen['right_before'] - seen['wrong_before'])} "
           f"| {pct(1 - seen['right_after'] - seen['wrong_after'])} |", "",
           "Right answers the gate turns away, by fault (windows): "
           + (", ".join(f"{f} {n}" for f, n in seen["right_answers_lost_by_fault"].items()) or "none")
           + ". These go to the LLM agent, so they cost tokens. The gate only knows a slow database from the "
           "'slow query' log line, which a query must take over 250 ms to write, so milder slowdowns are turned away.", ""]
    out = ROOT / "results" / "ml"
    (out / "gate.json").write_text(json.dumps({"threshold": THRESHOLD, "seen": seen, "unseen": unseen, "unseen_mean": mean}, indent=1))
    (out / "gate.md").write_text("\n".join(md))
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
