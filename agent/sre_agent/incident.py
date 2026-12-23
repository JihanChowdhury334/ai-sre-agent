"""Incident workflow: investigate, open a GitHub Issue, wait for a human, then fix and verify.

    python -m sre_agent.cli --alert "orders: checkout failures above 5%" --github-issue

1. The agent investigates as usual, but its proposed fix is held (PENDING) instead of run.
2. A GitHub Issue opens with the diagnosis, the evidence the agent looked at and the proposed fix.
3. Someone with write access to the repo comments `/approve` (or `/reject`). Comments from anyone else,
   from bots, and the agent's own comments (marked with a hidden tag) are ignored.
4. On approval the fix runs, the agent re-checks the service until it looks healthy, and the issue gets a
   timeline (detected, investigated, root cause, ticket, approved, fix applied, resolved) and is closed.
   An escalation stays open: a person owns it from there.

Needs GITHUB_TOKEN (a fine-grained token with Issues read/write on the repo) and GITHUB_REPOSITORY (owner/name).
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Callable

import httpx

from . import telemetry
from .config import SERVICES, AgentConfig
from .tools import PENDING, Incident, Trace, execute_remediation

WRITE_PERMISSIONS = {"admin", "maintain", "write"}
APPROVE = re.compile(r"^\s*/approve\b", re.I | re.M)
REJECT = re.compile(r"^\s*/reject\b", re.I | re.M)
MARKER = "<!-- ai-sre-agent -->"  # on everything the agent writes, so it never approves itself


class GitHub:
    """The handful of GitHub REST calls the workflow needs."""

    def __init__(self, repo: str | None = None, token: str | None = None, api: str = "https://api.github.com"):
        self.repo = repo or os.environ["GITHUB_REPOSITORY"]
        token = token or os.environ["GITHUB_TOKEN"]
        self.http = httpx.Client(base_url=api, timeout=20, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ai-sre-agent"})

    def _req(self, method: str, path: str, **kw) -> dict | list:
        r = self.http.request(method, path, **kw)
        r.raise_for_status()
        return r.json() if r.content else {}

    def create_issue(self, title: str, body: str, labels: list[str]) -> dict:
        return self._req("POST", f"/repos/{self.repo}/issues", json={"title": title, "body": f"{body}\n\n{MARKER}", "labels": labels})

    def comment(self, number: int, body: str) -> dict:
        return self._req("POST", f"/repos/{self.repo}/issues/{number}/comments", json={"body": f"{body}\n\n{MARKER}"})

    def comments(self, number: int) -> list[dict]:
        return self._req("GET", f"/repos/{self.repo}/issues/{number}/comments", params={"per_page": 100})

    def permission(self, user: str) -> str:
        try:
            return self._req("GET", f"/repos/{self.repo}/collaborators/{user}/permission")["permission"]
        except httpx.HTTPStatusError:
            return "none"

    def close(self, number: int) -> dict:
        return self._req("PATCH", f"/repos/{self.repo}/issues/{number}", json={"state": "closed", "state_reason": "completed"})


@dataclass
class Decision:
    approved: bool
    by: str
    at: float


def wait_for_decision(gh: GitHub, number: int, timeout: float, poll: float = 10,
                      sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.time) -> Decision | None:
    """Poll the issue until someone with write access comments /approve or /reject."""
    end = now() + timeout
    checked: set[int] = set()
    while True:
        for c in gh.comments(number):
            if c["id"] in checked:
                continue
            checked.add(c["id"])
            user = c["user"]["login"]
            verdict = True if APPROVE.search(c["body"]) else False if REJECT.search(c["body"]) else None
            if verdict is None or MARKER in c["body"] or c["user"].get("type") == "Bot":
                continue
            if gh.permission(user) in WRITE_PERMISSIONS:
                return Decision(verdict, user, now())
        if now() >= end:
            return None
        sleep(poll)


def evidence(trace: Trace, limit: int = 8) -> list[str]:
    """Short lines summarizing what the agent saw, taken from its tool results (not from the model's text)."""
    out = []
    for s in trace.steps:
        r = s["result"]
        if s["tool"] == "get_service_metrics" and "requests_per_s" in r:
            pool = r.get("db_pool") or {}
            out.append(f"`{r['service']}` metrics: {r['error_rate_5xx']:.1%} 5xx, p95 {r['latency_p95_ms']} ms, "
                       f"CPU {r['cpu_cores_used']} cores, RSS {r['memory_rss_mb']} MB "
                       f"(+{r['memory_growth_mb_per_min']} MB/min), DB pool {pool.get('in_use')}/{pool.get('max')} "
                       f"with {pool.get('waiting')} waiting")
        elif s["tool"] == "get_service_metrics" and "error" in r:
            out.append(f"`{s['args'].get('service')}` metrics unavailable: {r['error']}")
        elif s["tool"] == "get_error_logs" and r.get("groups"):
            g = r["groups"][0]
            out.append(f"`{r['service']}` logs: {r['matching_lines']} warning/error lines; top: \"{g['msg']}\" x{g['count']} "
                       f"(e.g. {json.dumps(g['example'])[:160]})")
        elif s["tool"] == "get_recent_deploys":
            for svc, d in r.items():
                for dep in (d.get("deploys_in_window") or []) if isinstance(d, dict) else []:
                    out.append(f"`{svc}` deployed {dep.get('version')} during the incident window ({dep.get('note', '')})")
    seen, uniq = set(), []
    for line in out:  # keep the latest reading per service and kind
        key = line.split(":")[0]
        if key in seen:
            uniq = [u for u in uniq if u.split(":")[0] != key]
        seen.add(key)
        uniq.append(line)
    return uniq[-limit:]


def issue_body(trace: Trace, pending: dict | None) -> str:
    d = trace.diagnosis or {}
    lines = [f"**Alert:** {trace.incident.alert}", "",
             f"**Root cause:** `{d.get('root_cause_service', 'unknown')}` / `{d.get('fault_type', 'unknown')}` "
             f"(confidence {d.get('confidence', '?')})", "", d.get("summary", "") or "", ""]
    if d.get("disputed_by"):
        lines += [f"**The telemetry disagrees with this diagnosis:** {d['disputed_by']}. Please check.", ""]
    lines += ["### Evidence"]
    lines += [f"- {e}" for e in evidence(trace)] or ["- (no tool results)"]
    lines += ["", "### Proposed fix"]
    if pending:
        lines += [f"**{pending['action']} `{pending['service']}`**: {pending['reason']}", "",
                  "Comment `/approve` to run it or `/reject` to decline. Only people with write access to this "
                  "repository can approve."]
    else:
        lines += ["None proposed."]
    lines += ["", f"<sub>agent {trace.agent}{' / ' + trace.model if trace.model else ''}, {len(trace.steps)} tool calls, "
              f"incident {trace.incident.id}</sub>"]
    return "\n".join(lines)


def verify_recovery(cfg: AgentConfig, service: str, timeout: float = 60, metrics=None,
                    sleep: Callable[[float], None] = time.sleep) -> tuple[bool, dict]:
    """Re-check the fixed service the same way the agent observes it, until it looks healthy."""
    metrics = metrics or telemetry.make_metrics(cfg)
    end = time.time() + timeout
    last: dict = {}
    while True:
        health = telemetry.health(cfg, service)
        last = metrics.summary(service) if health.get("status") == "up" else {"health": health}
        if health.get("status") == "up" and "error" not in last and last.get("error_rate_5xx", 1) < 0.02 \
                and (last.get("db_pool") or {}).get("waiting", 0) == 0:
            return True, last
        if time.time() >= end:
            return False, last
        sleep(5)


def timeline_table(events: list[dict]) -> str:
    rows = ["| stage | at | detail |", "|---|---|---|"]
    rows += [f"| {e['stage']} | +{e['t']:.0f}s | {e['detail']} |" for e in events]
    return "\n".join(rows)


def run_incident(incident: Incident, investigate: Callable, cfg: AgentConfig, gh: GitHub,
                 approve_timeout: float = 1800, poll: float = 10, verify_timeout: float = 60, metrics=None) -> dict:
    """investigate(incident, approver) -> Trace. Returns the trace dict plus the issue and full timeline."""
    trace: Trace = investigate(incident, lambda _p: PENDING)
    base = incident.window_start
    rel = lambda ts: round(ts - base, 1)  # noqa: E731
    events = trace.timeline()
    pending = next((r for r in trace.remediations if r.get("approved") is None), None)
    d = trace.diagnosis or {}
    title = (f"[incident] {d.get('root_cause_service', '?')}: {d.get('fault_type', 'unknown')}"
             f" - {incident.alert}")[:120]
    issue = gh.create_issue(title, issue_body(trace, pending), labels=["incident"])
    events.append({"stage": "ticket opened", "t": rel(time.time()), "detail": f"#{issue['number']}"})
    outcome = ("no fix proposed, but the telemetry disagrees; leaving the issue open" if d.get("disputed_by")
               else "no fix proposed")
    if pending:
        decision = wait_for_decision(gh, issue["number"], approve_timeout, poll)
        if decision is None:
            outcome = "approval timed out; nothing was changed"
            pending["approved"] = False
        elif not decision.approved:
            outcome = f"rejected by @{decision.by}; nothing was changed"
            pending.update(approved=False, decided_by=decision.by)
            events.append({"stage": "fix rejected", "t": rel(decision.at), "detail": f"@{decision.by}"})
        else:
            pending.update(approved=True, decided_by=decision.by)
            events.append({"stage": "fix approved", "t": rel(decision.at), "detail": f"@{decision.by}"})
            pending["result"] = execute_remediation(cfg, pending["service"], pending["action"])
            events.append({"stage": "fix applied", "t": rel(time.time()),
                           "detail": f"{pending['action']} {pending['service']}: {'ok' if pending['result']['ok'] else 'FAILED'}"})
            if pending["action"] == "escalate":
                outcome = "escalated to on-call; leaving the issue open"
            elif pending["service"] in SERVICES and pending["result"]["ok"]:
                ok, seen = verify_recovery(cfg, pending["service"], verify_timeout, metrics)
                pending["verified"] = ok
                outcome = "resolved: service healthy after the fix" if ok else "fix applied but the service still looks unhealthy"
                events.append({"stage": "resolved" if ok else "not recovered", "t": rel(time.time()),
                               "detail": json.dumps({k: seen.get(k) for k in ("error_rate_5xx", "latency_p95_ms", "memory_rss_mb", "cpu_cores_used") if k in seen})})
            else:
                outcome = "the fix did not run successfully"
    events.sort(key=lambda e: e["t"])
    gh.comment(issue["number"], f"**Outcome:** {outcome}\n\n### Timeline (seconds after the alert window opened)\n\n"
                                f"{timeline_table(events)}")
    if outcome.startswith("resolved") or (not pending and d.get("fault_type") == "none"
                                              and not d.get("disputed_by")):
        gh.close(issue["number"])
    out = trace.to_dict()
    out.update(issue={"number": issue["number"], "url": issue.get("html_url")}, outcome=outcome, timeline=events)
    return out
