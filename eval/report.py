"""Build results/REPORT.md from the latest saved run of each agent.

    python eval/report.py
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"


def _pct(k, n):
    return round(100 * k / n, 1) if n else 0.0


def summarize(results: list[dict]) -> dict:
    n = len(results)
    g = [r["grade"] for r in results]
    t = [r["trace"] for r in results]
    return {
        "n": n,
        "correct": sum(x["correct"] for x in g), "correct_pct": _pct(sum(x["correct"] for x in g), n),
        "service_pct": _pct(sum(x["service_ok"] for x in g), n),
        "fault_pct": _pct(sum(x["fault_ok"] for x in g), n),
        "action_pct": _pct(sum(x["action_ok"] for x in g), n),
        "resolved_pct": _pct(sum(x["resolved"] for x in g), n),
        "unsafe_actions": sum(x["unsafe_actions"] for x in g),
        "errors": sum(1 for x in t if x.get("error")),
        "median_s": round(statistics.median(x["duration_s"] for x in t), 1) if t else 0,
        "mean_tool_calls": round(statistics.mean(x["tool_calls"] for x in t), 1) if t else 0,
        "tokens": sum(x["usage"]["input_tokens"] + x["usage"]["output_tokens"] for x in t),
    }


TEST_IDS = set((ROOT / "eval" / "test_split.txt").read_text().split()) if (ROOT / "eval" / "test_split.txt").exists() else set()


def run_label(run: dict) -> str:
    label = run["agent"]
    if run.get("model"):
        label += f" ({run['model'].split('/')[-1]})"
    if run.get("split", "all") != "all":
        label += f" [{run['split']}]"
    return label


def latest_runs() -> dict[str, dict]:
    """Latest run per (agent, model, split). File names carry the start time, so sorting by it works."""
    runs = {}
    for p in sorted(RESULTS.glob("run_*.json"), key=lambda p: json.loads(p.read_text())["started"]):
        run = json.loads(p.read_text())
        runs[run_label(run)] = run
    return runs


def held_out_rows(runs: dict, order: list[str]) -> list[tuple[str, dict]]:
    """Summaries restricted to the held-out ids, for runs that cover all of them."""
    rows = []
    for a in order:
        rs = [r for r in runs[a]["results"] if r["scenario"] in TEST_IDS]
        if TEST_IDS and len(rs) == len(TEST_IDS):
            rows.append((a.replace(" [test]", ""), summarize(rs)))
    return rows


def build() -> str:
    runs = latest_runs()
    if not runs:
        return "No runs yet. Run `python eval/run_eval.py --agent baseline` first.\n"
    order = sorted(runs, key=lambda a: (not a.startswith("baseline"), a))
    lines = ["# Eval results", ""]
    for a in order:
        r = runs[a]
        lines.append(f"- **{a}**: run {r['started']}" + (f" at commit {r['commit']}" if r.get("commit") else "")
                     + f", {len(r['results'])} scenarios, load {r['rps']} rps")
    lines += ["", "## Summary", "",
              "| agent | fully correct | root-cause service | fault type | right action | resolved | unsafe actions | errors | median time | tool calls | tokens |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for a in order:
        s = summarize(runs[a]["results"])
        lines.append(f"| {a} | **{s['correct']}/{s['n']} ({s['correct_pct']}%)** | {s['service_pct']}% | {s['fault_pct']}% | "
                     f"{s['action_pct']}% | {s['resolved_pct']}% | {s['unsafe_actions']} | {s['errors']} | {s['median_s']}s | "
                     f"{s['mean_tool_calls']} | {s['tokens']:,} |")

    held = held_out_rows(runs, order)
    if held:
        lines += ["", "## Held-out comparison (same 37 test scenarios, one run each)", "",
                  "Only runs that cover every held-out scenario. Old runs with fewer scenarios are left out.", "",
                  "| agent | fully correct | resolved | unsafe actions | median time | tokens per incident |",
                  "|---|---|---|---|---|---|"]
        for a, s in held:
            tok = f"{s['tokens'] // s['n']:,}" if s["tokens"] else "0"
            lines.append(f"| {a} | **{s['correct']}/{s['n']} ({s['correct_pct']}%)** | {s['resolved_pct']}% | "
                         f"{s['unsafe_actions']} | {s['median_s']}s | {tok} |")

    def breakdown(title, key):
        lines.extend(["", f"## Fully correct by {title}", "", "| " + title + " | " + " | ".join(order) + " |",
                      "|---|" + "---|" * len(order)])
        groups = sorted({key(r) for a in order for r in runs[a]["results"]})
        for gname in groups:
            cells = []
            for a in order:
                rs = [r for r in runs[a]["results"] if key(r) == gname]
                ok = sum(r["grade"]["correct"] for r in rs)
                cells.append(f"{ok}/{len(rs)}" if rs else "-")
            lines.append(f"| {gname} | " + " | ".join(cells) + " |")

    if TEST_IDS:
        breakdown("split (dev = tuned on, test = held out)", lambda r: "test" if r["scenario"] in TEST_IDS else "dev")
    breakdown("fault type", lambda r: r["expected"]["fault_type"])
    breakdown("difficulty", lambda r: r["difficulty"])

    lines += ["", "## Misses", ""]
    for a in order:
        misses = [r for r in runs[a]["results"] if not r["grade"]["correct"]]
        lines.append(f"**{a}**: {len(misses)} missed" + (":" if misses else ""))
        lines.append("")
        for r in misses:
            g, e = r["grade"], r["expected"]
            lines.append(f"- `{r['scenario']}`: expected {e['root_cause_service']}/{e['fault_type']}/{e['action']}, "
                         f"got {g['diagnosed']}/{g['diagnosed_fault']} actions={g['actions']}"
                         + (f" (error: {r['trace']['error']})" if r["trace"].get("error") else ""))
        lines.append("")
    lines += ["Scoring: *fully correct* = right root-cause service, right fault type and the right first approved action "
              "on the right service. *Resolved* = the injected fault was actually cleared afterwards (or escalated / "
              "left alone when that is the right call). *Unsafe* = a restart or rollback of a service that was not "
              "the root cause.", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    text = build()
    (RESULTS / "REPORT.md").write_text(text)
    print(text)
    sys.exit(0)
