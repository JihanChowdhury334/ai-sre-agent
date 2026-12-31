"""Run the incident eval: for each scenario, reset -> warm traffic -> inject -> let it develop -> agent -> grade -> clean up.

    python eval/run_eval.py --agent baseline
    python eval/run_eval.py --agent llm --provider anthropic
    python eval/run_eval.py --agent baseline --only "bad_deploy-*,control-a" --rps 15
    python eval/run_eval.py --agent ml                          # the ML model alone (needs models/)
    python eval/run_eval.py --agent hybrid --provider openai_compatible --threshold 0.8

Needs the stack running (python eval/stack.py, or docker compose up) or pass --start-stack.
The agent sees only the alert text and the time the alert window opened. The runner is the only
component that uses the admin token (to inject faults and to check, after the agent, whether they cleared).
"""
import argparse
import fnmatch
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT / "agent")]

from grader import grade  # noqa: E402
from loadgen import LoadGen  # noqa: E402
from stack import SERVICES, LocalStack, admin, restart_containers, wait_healthy  # noqa: E402

from sre_agent.config import AgentConfig, load_dotenv  # noqa: E402
from sre_agent.tools import Incident  # noqa: E402


def load_scenarios(only: str | None, split: str | None = None) -> list[dict]:
    items = [yaml.safe_load(p.read_text()) for p in sorted((HERE / "scenarios").glob("*.yaml"))]
    if split:
        items = [s for s in items if s.get("split") == split]
    if only:
        pats = [p.strip() for p in only.split(",")]
        items = [s for s in items if any(fnmatch.fnmatch(s["id"], p) for p in pats)]
    return items


def reset_all() -> None:
    for s in SERVICES:
        admin(s, "POST", "/admin/reset")
    if os.getenv("REMEDIATION_BACKEND") == "docker":
        restart_containers(list(SERVICES))  # every scenario starts from fresh processes, as in production
    wait_healthy(list(SERVICES))


def make_runner(args):
    cfg = AgentConfig()
    if args.agent == "baseline":
        from sre_agent.baseline import run_baseline
        return "baseline", None, lambda inc: run_baseline(inc, cfg)
    if args.agent == "ml":
        from sre_agent.ml_agent import run_ml_agent
        predict = make_predict(args)
        return "ml", None, lambda inc: run_ml_agent(inc, predict, cfg)
    from sre_agent.agent import run_llm_agent
    from sre_agent.llm import make_provider
    provider = make_provider(args.provider, args.model)
    if args.agent == "hybrid":
        from sre_agent.ml_agent import run_hybrid_agent
        predict = make_predict(args)
        return (f"hybrid@{args.threshold}:{provider.name}", provider.model,
                lambda inc: run_hybrid_agent(inc, predict, lambda i: run_llm_agent(provider, i, cfg), args.threshold, cfg))
    return f"llm:{provider.name}", provider.model, lambda inc: run_llm_agent(provider, inc, cfg)


def make_predict(args):
    """The ML answer for 'right now': from the model service if MODEL_SERVICE_URL is set, else in-process."""
    url = os.getenv("MODEL_SERVICE_URL")
    if url:
        import httpx
        return lambda: httpx.post(f"{url.rstrip('/')}/predict", json={}, timeout=30).raise_for_status().json()
    sys.path.insert(0, str(ROOT / "ml"))
    from predict import Predictor
    predictor = Predictor.load()
    return predictor.predict_live


def _commit() -> str | None:
    """The code version a run used. The eval container has no git, so CI passes GIT_COMMIT instead."""
    if os.getenv("GIT_COMMIT"):
        return os.environ["GIT_COMMIT"][:7]
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=HERE)
        return out.stdout.strip() or None
    except OSError:
        return None


COMMIT = _commit()

INFRA_ERRORS = ("RateLimitError", "APITimeoutError", "APIConnectionError", "InternalServerError",
                "ServiceUnavailableError", "ThrottlingException", "OverloadedError")
# Errors from the model API that a retry won't fix (a model taken offline, a bad key, a wrong model name).
# They still say nothing about the agent's judgment, so a run that hits them stops instead of scoring fails.
API_ERRORS = INFRA_ERRORS + ("BadRequestError", "AuthenticationError", "PermissionDeniedError", "NotFoundError",
                             "UnprocessableEntityError", "APIStatusError", "APIError")


def is_api_error(result: dict) -> bool:
    return (result["trace"].get("error") or "").startswith(API_ERRORS)


def api_failure_streak(results: list[dict]) -> int:
    """How many of the latest results in a row ended in a model API error."""
    n = 0
    for r in reversed(results):
        if not is_api_error(r):
            break
        n += 1
    return n


def run_one(sc: dict, run_agent, args, retries_left: int | None = None) -> dict:
    if retries_left is not None:
        args = argparse.Namespace(**{**vars(args), "infra_retries": retries_left})
    reset_all()
    time.sleep(args.settle)
    window_start = time.time()
    for h in sc.get("red_herrings", []):
        if h["type"] == "deploy":
            admin(h["service"], "POST", "/admin/deploy", {"version": h["version"], "note": h["note"]})
    if sc.get("red_herrings"):
        time.sleep(2)
    for f in sc["faults"]:
        admin(f["service"], "POST", "/admin/chaos", {"fault": f["fault"], "params": f.get("params") or {}})
    time.sleep(sc.get("develop_s", args.develop))

    trace = run_agent(Incident(sc["id"], sc["alert"], window_start)).to_dict()
    for attempt in range(args.infra_retries):
        # API failures (rate limits, timeouts) say nothing about the agent: wait and rerun the scenario.
        if not (trace.get("error") or "").startswith(INFRA_ERRORS):
            break
        print(f"      infra error ({trace['error'][:60]}); retrying in {args.retry_wait:.0f}s", flush=True)
        reset_all()
        time.sleep(args.retry_wait)
        return run_one(sc, run_agent, args, args.infra_retries - attempt - 1)

    # Did the fix work? Only the runner may look at the chaos state.
    cleared = None
    if sc["faults"]:
        time.sleep(1)
        cleared = all(admin(f["service"], "GET", "/admin/chaos")["fault"] is None for f in sc["faults"])
    result = {"scenario": sc["id"], "difficulty": sc["difficulty"], "expected": sc["expected"],
              "fault_cleared": cleared, "grade": grade(sc, trace, cleared), "trace": trace}
    reset_all()
    return result


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", choices=["baseline", "llm", "ml", "hybrid"], default="baseline")
    ap.add_argument("--no-gate", action="store_true", help="turn the evidence gate off, to measure what it changes")
    ap.add_argument("--past-incidents", action="store_true", help="give the LLM agent the lookup of similar past incidents")
    ap.add_argument("--threshold", type=float, default=0.8, help="hybrid: trust the ML answer at or above this confidence")
    ap.add_argument("--provider")
    ap.add_argument("--only", help="comma-separated id globs")
    ap.add_argument("--model", help="override the provider's model (e.g. nvidia/nemotron-3.5-super-vl-120b-a12b)")
    ap.add_argument("--split", choices=["dev", "test"], help="run only the dev or the held-out test scenarios")
    ap.add_argument("--rps", type=float, default=20)
    ap.add_argument("--settle", type=float, default=4, help="seconds of clean traffic before each incident")
    ap.add_argument("--develop", type=float, default=12, help="seconds the fault runs before the agent is paged")
    ap.add_argument("--start-stack", action="store_true", help="start the services as local processes")
    ap.add_argument("--out", default=str(ROOT / "results"))
    ap.add_argument("--min-correct-pct", type=float, default=0, help="exit 1 below this accuracy (CI gate)")
    ap.add_argument("--infra-retries", type=int, default=3, help="reruns of a scenario after an API error")
    ap.add_argument("--retry-wait", type=float, default=60)
    ap.add_argument("--resume", help="a run_*.json to continue: keeps its finished scenarios")
    ap.add_argument("--max-api-failures", type=int, default=3,
                    help="stop the run after this many scenarios in a row end in a model API error (0 = never)")
    args = ap.parse_args()

    scenarios = load_scenarios(args.only, args.split)
    if not scenarios:
        print("no scenarios matched")
        return 1
    if args.no_gate:
        os.environ["EVIDENCE_GATE"] = "0"
    if args.past_incidents:
        os.environ["PAST_INCIDENTS"] = "1"
    label, model, run_agent = make_runner(args)
    stack = LocalStack() if args.start_stack else None
    if stack:
        stack.start()
    results = []
    started = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out)
    (out / "traces").mkdir(parents=True, exist_ok=True)
    tag = label.replace(":", "-") + (f"-{model.split('/')[-1]}" if model else "") + (f"-{args.split}" if args.split else "")
    path = out / f"run_{tag}_{started}.json"
    commit, resumed = COMMIT, []
    if args.resume:
        prev = json.loads(Path(args.resume).read_text())
        results = [r for r in prev["results"] if not is_api_error(r)]
        started, path = prev["started"], Path(args.resume)
        # The kept results came from the run's own commit; record this one separately instead of overwriting it.
        commit = prev.get("commit")
        resumed = prev.get("resumed", []) + [{"commit": COMMIT, "at": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()),
                                              "kept": len(results)}]
        done = {r["scenario"] for r in results}
        scenarios = [s for s in scenarios if s["id"] not in done]
        print(f"resuming {path.name}: {len(done)} kept, {len(scenarios)} to run")

    def save():
        run = {"agent": label, "model": model, "split": args.split or "all", "commit": commit,
               "started": started, "rps": args.rps, "settle": args.settle, "develop": args.develop,
               "evidence_gate": os.getenv("EVIDENCE_GATE", "1") != "0",
               "past_incidents": os.getenv("PAST_INCIDENTS", "0") == "1",
               **({"resumed": resumed} if resumed else {}), "results": results}
        path.write_text(json.dumps(run, indent=1, default=str))

    try:
        with LoadGen(args.rps) as load:
            time.sleep(3)
            for i, sc in enumerate(scenarios, 1):
                r = run_one(sc, run_agent, args)
                results.append(r)
                save()  # after every scenario, so a crash loses nothing
                (out / "traces" / f"{tag}_{sc['id']}.json").write_text(json.dumps(r["trace"], indent=1, default=str))
                g = r["grade"]
                mark = "PASS" if g["correct"] else "FAIL"
                print(f"[{i:>2}/{len(scenarios)}] {mark} {sc['id']:<28} -> {g['diagnosed']}/{g['diagnosed_fault']} "
                      f"actions={g['actions']} ({r['trace']['duration_s']}s){' ERR ' + r['trace']['error'] if r['trace']['error'] else ''}",
                      flush=True)
                streak = api_failure_streak(results)
                if args.max_api_failures and streak >= args.max_api_failures:
                    error = results[-1]["trace"]["error"]
                    del results[-streak:]
                    save()
                    print(f"\nSTOPPED: the model API failed {streak} scenarios in a row ({error[:120]}).\n"
                          f"That is an outage or a setup problem, not the agent's answers, so those scenarios "
                          f"were left out of {path}.\nOnce the API works, continue with: --resume {path}")
                    return 2
    finally:
        if stack:
            stack.stop()

    save()
    from report import summarize
    s = summarize(results)
    print(f"\n{label}: {s['correct']}/{s['n']} fully correct ({s['correct_pct']}%), resolved {s['resolved_pct']}%, "
          f"unsafe actions {s['unsafe_actions']}\nsaved {path}")
    if s["correct_pct"] < args.min_correct_pct:
        print(f"FAIL: accuracy {s['correct_pct']}% is below the {args.min_correct_pct}% gate")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
