"""Investigate an incident from the command line.

    python -m sre_agent.cli --alert "orders 5xx rate above 5%" [--agent llm|baseline] [--ask] [--window 120]
    python -m sre_agent.cli --alert "..." --github-issue   # open an issue, wait for /approve, fix, verify, close
"""
import argparse
import json
import time
import uuid

from .config import AgentConfig, load_dotenv
from .tools import Incident, ask_human, auto_approve


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description="AI SRE agent")
    ap.add_argument("--alert", required=True)
    ap.add_argument("--agent", choices=["llm", "baseline"], default="llm")
    ap.add_argument("--provider", help="anthropic | bedrock | openai_compatible (default: LLM_PROVIDER)")
    ap.add_argument("--window", type=float, default=120, help="seconds of history to look at")
    ap.add_argument("--ask", action="store_true", help="ask a human before any remediation (default for the CLI)")
    ap.add_argument("--yes", action="store_true", help="auto-approve remediations")
    ap.add_argument("--trace", help="write the JSON trace here")
    ap.add_argument("--github-issue", action="store_true",
                    help="open a GitHub Issue and run the fix only after a /approve comment (needs GITHUB_TOKEN, GITHUB_REPOSITORY)")
    ap.add_argument("--approve-timeout", type=float, default=1800, help="seconds to wait for /approve")
    args = ap.parse_args()

    incident = Incident(id=uuid.uuid4().hex[:8], alert=args.alert, window_start=time.time() - args.window)
    approver = auto_approve if args.yes else ask_human
    cfg = AgentConfig()
    if args.agent == "baseline":
        from .baseline import run_baseline
        investigate = lambda inc, appr: run_baseline(inc, cfg, appr)  # noqa: E731
    else:
        from .agent import run_llm_agent
        from .llm import make_provider
        provider = make_provider(args.provider)
        investigate = lambda inc, appr: run_llm_agent(provider, inc, cfg, appr)  # noqa: E731
    if args.github_issue:
        from .incident import GitHub, run_incident
        out = run_incident(incident, investigate, cfg, GitHub(), approve_timeout=args.approve_timeout)
        print(f"issue: {out['issue']['url']}\noutcome: {out['outcome']}")
    else:
        out = investigate(incident, approver).to_dict()
    if args.trace:
        with open(args.trace, "w") as f:
            json.dump(out, f, indent=2, default=str)
    print(json.dumps({k: out[k] for k in ("agent", "model", "duration_s", "tool_calls", "usage", "diagnosis", "remediations", "error")}, indent=2, default=str))


if __name__ == "__main__":
    main()
