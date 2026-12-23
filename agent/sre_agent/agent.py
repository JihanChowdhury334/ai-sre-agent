"""The LLM SRE agent: a tool-calling loop with a step limit, human-approved remediation and a JSON trace."""
from __future__ import annotations

import time

from .llm import Provider, ToolCall
from .tools import Approver, Incident, Toolbox, Trace, auto_approve, render
from .config import AgentConfig

SYSTEM_PROMPT = """You are the on-call SRE for a small online shop. An alert has fired. Find the root cause,
fix it if a safe fix exists, and report.

System: three HTTP services on one shared Postgres database. orders is the entry point; it calls users
(to validate the customer) and payments (to charge). users and payments only talk to Postgres.

You can only observe through your tools: health checks, metrics, error logs, deploy history and the
dependency graph. Work like an experienced engineer:
1. Get an overview (list_services), then check metrics for every service, not just the one in the alert.
2. Separate symptoms from causes. A service whose own CPU, memory, DB pool and logs look normal, but whose
   calls to a dependency are failing or slow, is a victim; follow the dependency. Errors that appear in
   several services at once point at something they share.
3. Confirm with a second, independent signal before deciding (for example logs or deploy timing that agree
   with the metrics). Deploys in the window are only suspicious if errors follow them in that service.
4. Map the cause to a fault type:
   - memory_leak: RSS far above normal and/or climbing steadily (well over 25 MB/min) in one service -> restart
   - cpu_saturation: one service using several times the normal CPU (0.2+ cores vs ~0.05), usually with
     higher latency; latency may already be back under the alert threshold when you look -> restart
   - db_connection_leak: one service's DB pool pinned at max with pool timeouts -> restart
   - bad_deploy: errors in one service starting right after a deploy of a new version -> rollback
     (a restart does not fix a bad release)
   - service_down: a service not answering health checks or metrics scrapes -> restart
   - db_slow: slow queries across several services at once; root cause postgres -> escalate (no automated fix)
   - none: every service is within normal ranges, CPU included (false alarm) -> no remediation
5. Propose one remediation per independent root cause with propose_remediation (a human approves each);
   usually there is exactly one, and none when the fault is none. Never act on a victim. You may re-check
   metrics afterwards. If two services are broken independently, fix both and submit the more severe one.
6. Finish by calling submit_diagnosis exactly once. Keep your text between tool calls short."""

HISTORY_PROMPT = """

Before you propose a remediation or submit "none", call find_similar_incidents once, after reading the metrics of every
service, and compare what it returns with your own readings. When they disagree, trust the readings."""


def run_llm_agent(provider: Provider, incident: Incident, cfg: AgentConfig | None = None,
                  approver: Approver = auto_approve, metrics=None) -> Trace:
    cfg = cfg or AgentConfig()
    trace = Trace(incident, agent=f"llm:{provider.name}", model=provider.model)
    tools = Toolbox(cfg, incident, trace, approver, metrics)
    prompt = SYSTEM_PROMPT + (HISTORY_PROMPT if cfg.past_incidents else "")
    nudges = 0
    try:
        conv = provider.conversation(prompt, tools.specs)
        turn = conv.send_user(f"ALERT: {incident.alert}\nInvestigate, remediate if appropriate, then submit_diagnosis.")
        for _ in range(cfg.max_steps):
            _account(trace, turn)
            if turn.text.strip():
                trace.notes.append(turn.text.strip())
            if not turn.tool_calls:
                if turn.stop_reason == "refusal" or nudges >= 2:
                    break
                nudges += 1
                turn = conv.send_user("Continue the investigation with your tools, and finish with submit_diagnosis.")
                continue
            results: list[tuple[ToolCall, str]] = []
            for call in turn.tool_calls:
                results.append((call, render(tools.call(call.name, call.args))))
            if tools.done:
                break
            turn = conv.send_tool_results(results)
        else:
            trace.error = f"step limit ({cfg.max_steps}) reached"
        if not tools.done and not trace.error:
            trace.error = "agent stopped without submitting a diagnosis"
    except Exception as exc:  # noqa: BLE001 - record provider/API failures in the trace
        trace.error = f"{type(exc).__name__}: {exc}"
    trace.finished = time.time()
    return trace


def _account(trace: Trace, turn) -> None:
    trace.usage["llm_calls"] += 1
    trace.usage["input_tokens"] += turn.input_tokens
    trace.usage["output_tokens"] += turn.output_tokens
