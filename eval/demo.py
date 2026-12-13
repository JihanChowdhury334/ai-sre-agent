"""A narrated, live run of one incident, for watching (and recording the README GIF).

    python eval/demo.py                                  # baseline agent on db_conn_leak-orders-a
    python eval/demo.py --agent llm --scenario bad_deploy-users-a

It drives the real stack the same way run_eval.py does: steady customer traffic, a fault injected by the
harness, then the agent paged with only the alert text. The agent never sees the chaos state; the demo
prints what was injected so the viewer knows the answer, and it checks the fault cleared at the end.
Each tool call is printed as it returns. Fixes are auto-approved here; in production a human approves
them in the incident ticket (sre_agent.cli --github-issue).

Recording docs/demo.gif (asciinema from pip, agg from github.com/asciinema/agg releases):
    asciinema rec -c "python eval/demo.py --agent llm ..." demo.cast   # in a 112x42 terminal
    agg --idle-time-limit 2 --last-frame-duration 6 --font-size 14 --theme monokai demo.cast docs/demo.gif
"""
import argparse
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "agent")]

from loadgen import LoadGen  # noqa: E402
from run_eval import load_scenarios, make_runner, reset_all  # noqa: E402
from stack import admin  # noqa: E402

from sre_agent.config import load_dotenv  # noqa: E402
from sre_agent.tools import Incident, Toolbox  # noqa: E402

BOLD, DIM, RED, GREEN, CYAN, YELLOW, RESET = "\033[1m", "\033[2m", "\033[31m", "\033[32m", "\033[36m", "\033[33m", "\033[0m"
if not sys.stdout.isatty() and not os.getenv("FORCE_COLOR"):
    BOLD = DIM = RED = GREEN = CYAN = YELLOW = RESET = ""


def say(text: str = "", pause: float = 0.0) -> None:
    print(text, flush=True)
    time.sleep(pause)


def ok_share(before: dict, after: dict) -> tuple[float, int]:
    """Share of customer requests that got a 2xx between two LoadGen.counts snapshots."""
    delta = {k: after.get(k, 0) - before.get(k, 0) for k in after}
    total = sum(delta.values())
    good = sum(v for k, v in delta.items() if k.startswith("2"))
    return (good / total if total else 1.0), total


def customer_line(label: str, share: float, n: int) -> str:
    color = GREEN if share >= 0.99 else (YELLOW if share >= 0.9 else RED)
    return f"  {label:<22} {color}{share:6.1%}{RESET} of {n} customer requests succeeded"


def summarize(name: str, args: dict, result: dict) -> str:
    """One readable line per tool result: the numbers an engineer would glance at."""
    if "error" in result:
        return f"{RED}error:{RESET} {str(result['error'])[:110]}"
    if name == "list_services":
        return "  ".join(f"{s}={v.get('status', '?')}" for s, v in result.items() if s != "postgres")
    if name == "get_service_metrics":
        pool = result.get("db_pool") or {}
        return (f"p95 {result.get('latency_p95_ms')} ms  5xx {result.get('error_rate_5xx', 0):.0%}  "
                f"cpu {result.get('cpu_cores_used')}  rss {result.get('memory_rss_mb')} MB "
                f"({result.get('memory_growth_mb_per_min') or 0:+.1f}/min)  pool {pool.get('in_use')}/{pool.get('max')}"
                f" waiting {pool.get('waiting')}")
    if name == "get_error_logs":
        groups = result.get("groups") or []
        g = groups[0] if groups else {}
        why = str((g.get("example") or {}).get("error", ""))[:60]
        top = f"  top: {g.get('msg')} x{g.get('count')}{': ' + why if why else ''}" if groups else ""
        return f"{result.get('matching_lines', 0)} error lines{top}"
    if name == "get_recent_deploys":
        moved = [f"{s} -> {d['deploys_in_window'][-1].get('version')}" for s, d in result.items()
                 if isinstance(d, dict) and d.get("deploys_in_window")]
        return "deploys in window: " + (", ".join(moved) or "none")
    if name == "get_dependency_graph":
        return "dependency map"
    if name == "propose_remediation":
        verdict = f"{GREEN}approved{RESET}" if result.get("approved") else f"{YELLOW}not approved{RESET}"
        detail = (result.get("result") or {}).get("detail", "")
        return f"{BOLD}{args.get('action')} {args.get('service')}{RESET}  {verdict}  {DIM}{detail}{RESET}"
    if name == "submit_diagnosis":
        return "submitted"
    return str(result)[:110]


def live_tool_calls() -> None:
    """Print each tool call as the agent makes it (wraps Toolbox.call; the agent code is unchanged)."""
    original = Toolbox.call

    def call(self, name, args):
        result = original(self, name, args)
        shown = ", ".join(f"{v}" for v in (args or {}).values() if not isinstance(v, str) or len(v) < 25)
        say(f"  {DIM}{self.trace.elapsed():5.1f}s{RESET}  {CYAN}{name}({shown}){RESET}")
        say(f"           {summarize(name, args or {}, result)}")
        return result

    Toolbox.call = call


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scenario", default="db_conn_leak-orders-a")
    ap.add_argument("--agent", choices=["baseline", "llm", "ml", "hybrid"], default="baseline")
    ap.add_argument("--provider")
    ap.add_argument("--model")
    ap.add_argument("--threshold", type=float, default=0.8)
    ap.add_argument("--rps", type=float, default=20)
    ap.add_argument("--settle", type=float, default=6)
    ap.add_argument("--develop", type=float, default=12)
    args = ap.parse_args()

    found = load_scenarios(args.scenario)
    if len(found) != 1:
        print(f"no single scenario matches {args.scenario!r}")
        return 1
    sc = found[0]
    label, model, run_agent = make_runner(args)
    live_tool_calls()

    say(f"{BOLD}AI SRE agent demo{RESET}  {DIM}scenario {sc['id']}, agent {label}{(' ' + model) if model else ''}{RESET}\n")
    reset_all()
    with LoadGen(args.rps) as load:
        say(f"{BOLD}1. Normal traffic{RESET} ({args.rps:.0f} requests/s across users, orders, payments)")
        snap = dict(load.counts)
        time.sleep(args.settle)
        say(customer_line("healthy:", *ok_share(snap, load.counts)), 0.5)

        say(f"\n{BOLD}2. Something breaks{RESET} {DIM}(injected by the test harness; the agent cannot see this){RESET}")
        window_start = time.time()
        for f in sc["faults"]:
            admin(f["service"], "POST", "/admin/chaos", {"fault": f["fault"], "params": f.get("params") or {}})
            say(f"  {RED}{f['fault']} in {f['service']}{RESET}")
        snap = dict(load.counts)
        time.sleep(sc.get("develop_s", args.develop))
        say(customer_line("during the incident:", *ok_share(snap, load.counts)), 0.5)

        say(f"\n{BOLD}3. Alert fires, agent is paged{RESET} with only this text:")
        say(f"  {YELLOW}\"{sc['alert']}\"{RESET}\n", 0.5)
        trace = run_agent(Incident(sc["id"], sc["alert"], window_start)).to_dict()

        d = trace.get("diagnosis") or {}
        say(f"\n{BOLD}4. Diagnosis{RESET} after {trace['duration_s']} s and {trace['tool_calls']} tool calls")
        say(f"  root cause: {BOLD}{d.get('root_cause_service')} / {d.get('fault_type')}{RESET}"
            f"  (confidence {d.get('confidence')})")
        if d.get("summary"):
            say(f"  {DIM}{d['summary'][:220]}{RESET}")
        if trace.get("error"):
            say(f"  {RED}agent error: {trace['error']}{RESET}")

        snap = dict(load.counts)
        time.sleep(6)
        after = customer_line("after the fix:", *ok_share(snap, load.counts))
    exp = sc["expected"]
    right = d.get("root_cause_service") == exp["root_cause_service"] and d.get("fault_type") == exp["fault_type"]
    cleared = all(admin(f["service"], "GET", "/admin/chaos")["fault"] is None for f in sc["faults"])
    say(f"\n{BOLD}5. Result{RESET}")
    say(after)
    say(f"  diagnosis {'matches' if right else 'does NOT match'} the injected fault "
        f"({exp['root_cause_service']}/{exp['fault_type']}); fault {'cleared' if cleared else 'still active'}")
    reset_all()
    return 0 if right and cleared else 1


if __name__ == "__main__":
    sys.exit(main())
