"""Step 6 report: rule baseline vs ML only vs LLM only vs hybrid, on the same held-out scenarios.

    python eval/hybrid_report.py                 # reads results/hybrid/run_*.json, writes results/hybrid/REPORT.md

The four runs are made with the same settings (see the 'Run' line in the report), so every agent faced the
same scenarios under the same timing. The latest run of each kind is used.

Accuracy vs threshold: a real hybrid run gives one point. The other points are computed: for each scenario,
the hybrid at threshold t would have used the ML-only run's answer if decide(answer, t) says 'ml', and the
LLM-only run's result otherwise. This is exact if the model answer and the LLM's behaviour are the same as in
those runs. The real hybrid run is used to check that: the report shows how often the computed and the
measured hybrid agree.
"""
import argparse
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "agent"))
from sre_agent.ml_agent import decide  # noqa: E402

THRESHOLDS = [round(0.05 * k, 2) for k in range(21)]


def kind(run: dict) -> str:
    a = run["agent"]
    return "hybrid" if a.startswith("hybrid") else "llm" if a.startswith("llm") else a


def latest_by_kind(folder: Path) -> dict[str, dict]:
    runs = {}
    for p in sorted(folder.glob("run_*.json"), key=lambda p: json.loads(p.read_text())["started"]):
        run = json.loads(p.read_text())
        runs[kind(run)] = run
    return runs


def ml_answer(result: dict) -> dict | None:
    """The model's answer recorded in a trace (first step, tool ml_predict)."""
    steps = result["trace"].get("steps") or []
    if steps and steps[0]["tool"] == "ml_predict" and "error" not in steps[0]["result"]:
        return steps[0]["result"]
    return None


def row(results: list[dict]) -> dict:
    n = len(results)
    g = [r["grade"] for r in results]
    t = [r["trace"] for r in results]
    llm_incidents = sum(1 for x in t if x["usage"].get("llm_calls", 0) > 0)
    tokens = sum(x["usage"]["input_tokens"] + x["usage"]["output_tokens"] for x in t)
    return {
        "n": n,
        "root_cause_correct": sum(x["service_ok"] and x["fault_ok"] for x in g),
        "fully_correct": sum(x["correct"] for x in g),
        "unsafe_actions": sum(x["unsafe_actions"] for x in g),
        "mean_latency_s": round(statistics.mean(x["duration_s"] for x in t), 1),
        "median_latency_s": round(statistics.median(x["duration_s"] for x in t), 1),
        "llm_incidents_per_100": round(100 * llm_incidents / n, 1),
        "llm_calls_per_100": round(100 * sum(x["usage"].get("llm_calls", 0) for x in t) / n, 1),
        "tokens_per_100": round(100 * tokens / n),
    }


def simulate(ml: dict[str, dict], llm: dict[str, dict], threshold: float) -> list[dict]:
    """Per scenario: the ML-only result if the router trusts the ML answer at this threshold, else the LLM's."""
    out = []
    for sid, m in ml.items():
        a = ml_answer(m)
        use_ml = a is not None and decide(a, threshold) == "ml"
        out.append({**(m if use_ml else llm[sid]), "route": "ml" if use_ml else "llm"})
    return out


def plot(curve: list[dict], measured: dict | None, refs: dict[str, float], path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(7, 4.2))
    ts = [c["threshold"] for c in curve]
    ax.plot(ts, [c["root_cause_pct"] for c in curve], marker="o", ms=3, label="hybrid: root cause right (computed)")
    ax.plot(ts, [c["llm_share_pct"] for c in curve], ls="--", color="gray", label="hybrid: incidents sent to LLM")
    for name, v in refs.items():
        ax.axhline(v, lw=0.8, ls=":", color={"rule baseline": "C2", "ML only": "C3", "LLM only": "C4"}[name])
        ax.text(1.01, v, name, va="center", fontsize=8, transform=ax.get_yaxis_transform())
    if measured:
        ax.scatter([measured["threshold"]], [measured["root_cause_pct"]], color="black", zorder=5, label="hybrid: measured run")
    ax.set_xlabel("confidence threshold (trust the ML answer at or above)")
    ax.set_ylabel("% of held-out scenarios")
    ax.set_ylim(0, 102)
    ax.legend(loc="lower left", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def pct(a, n):
    return round(100 * a / n, 1) if n else 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(ROOT / "results" / "hybrid"))
    args = ap.parse_args()
    folder = Path(args.dir)
    runs = latest_by_kind(folder)
    missing = {"baseline", "ml", "llm"} - set(runs)
    if missing:
        print(f"missing runs in {folder}: {sorted(missing)}")
        return 1

    by_sid = {k: {r["scenario"]: r for r in run["results"]} for k, run in runs.items()}
    common = sorted(set.intersection(*(set(v) for v in by_sid.values())))
    sub = {k: {s: v[s] for s in common} for k, v in by_sid.items()}
    n = len(common)

    names = {"baseline": "Rule baseline", "ml": "ML only", "llm": f"LLM only ({(runs['llm'].get('model') or '').split('/')[-1]})"}
    if "hybrid" in runs:
        names["hybrid"] = f"Hybrid (threshold {runs['hybrid']['agent'].split('@')[1].split(':')[0]})"
    rows = {k: row(list(sub[k].values())) for k in names}

    curve = []
    for t in THRESHOLDS:
        sim = simulate(sub["ml"], sub["llm"], t)
        r = row(sim)
        curve.append({"threshold": t, "root_cause_pct": pct(r["root_cause_correct"], n),
                      "fully_correct_pct": pct(r["fully_correct"], n), "unsafe_actions": r["unsafe_actions"],
                      "llm_share_pct": pct(sum(x["route"] == "llm" for x in sim), n)})

    measured, agreement = None, None
    if "hybrid" in runs:
        th = float(runs["hybrid"]["agent"].split("@")[1].split(":")[0])
        measured = {"threshold": th, "root_cause_pct": pct(rows["hybrid"]["root_cause_correct"], n)}
        sim = {x["scenario"]: x for x in simulate(sub["ml"], sub["llm"], th)}
        same_route = sum(("route=ml" in (sub["hybrid"][s]["trace"].get("notes") or [""])[0]) == (sim[s]["route"] == "ml") for s in common)
        same_grade = sum(sub["hybrid"][s]["grade"]["correct"] == sim[s]["grade"]["correct"] for s in common)
        def label(r):
            a = ml_answer(r)
            return (a["service"], a["fault"]) if a else None
        same_ml = sum(label(sub["hybrid"][s]) == label(sub["ml"][s]) for s in common)
        agreement = {"same_route": same_route, "same_outcome": same_grade, "same_ml_answer": same_ml}

    refs = {"rule baseline": pct(rows["baseline"]["root_cause_correct"], n), "ML only": pct(rows["ml"]["root_cause_correct"], n),
            "LLM only": pct(rows["llm"]["root_cause_correct"], n)}
    plot(curve, measured, refs, folder / "accuracy_vs_threshold.png")
    (folder / "hybrid.json").write_text(json.dumps({"scenarios": common, "rows": rows, "curve": curve,
                                                    "agreement": agreement, "runs": {k: r["started"] for k, r in runs.items()}}, indent=1))

    settings = {k: (r.get("settle"), r.get("develop")) for k, r in runs.items()}
    md = ["# Rule baseline vs ML vs LLM vs hybrid", "",
          f"{n} held-out scenarios, the same for every agent. One run per agent. "
          f"Run settings (settle s, develop s): {settings}. Regenerate with `python eval/hybrid_report.py`.", "",
          "| agent | root cause right | fully correct (incl. right fix) | unsafe actions | mean latency | incidents sent to an LLM / 100 | LLM calls / 100 incidents | tokens / 100 incidents |",
          "|---|---|---|---|---|---|---|---|"]
    for k, name in names.items():
        r = rows[k]
        md.append(f"| {name} | {r['root_cause_correct']}/{n} ({pct(r['root_cause_correct'], n)}%) | {r['fully_correct']}/{n} "
                  f"({pct(r['fully_correct'], n)}%) | {r['unsafe_actions']} | {r['mean_latency_s']} s | {r['llm_incidents_per_100']} "
                  f"| {r['llm_calls_per_100']} | {r['tokens_per_100']:,} |")
    md += ["", "Latency = time from paging the agent to its diagnosis (fixes included). The ML and baseline paths "
               "make no LLM calls.", "", "## Accuracy vs threshold", "",
           "![accuracy vs threshold](accuracy_vs_threshold.png)", "",
           "Computed from the ML-only and LLM-only runs (see the top of `eval/hybrid_report.py`).", "",
           "| threshold | root cause right | fully correct | unsafe actions | sent to LLM |", "|---|---|---|---|---|"]
    for c in curve[::2]:
        md.append(f"| {c['threshold']:.1f} | {c['root_cause_pct']}% | {c['fully_correct_pct']}% | {c['unsafe_actions']} | {c['llm_share_pct']}% |")
    if agreement:
        md += ["", f"Check against the real hybrid run: same route in {agreement['same_route']}/{n} scenarios, "
                   f"same pass/fail in {agreement['same_outcome']}/{n}. (LLM runs are not deterministic, so some "
                   "difference is expected.)",
               "",
               f"Run-to-run variation of the live model: it gave the same answer (service and fault) in the ML-only "
               f"and the hybrid run in {agreement['same_ml_answer']}/{n} scenarios. The telemetry differs a little "
               "on every run, so one run is a sample, not a fixed score."]
    (folder / "REPORT.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
