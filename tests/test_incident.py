"""Incident workflow tests with a fake GitHub (no network)."""
import time

from sre_agent.config import AgentConfig
from sre_agent.incident import MARKER, issue_body, run_incident, wait_for_decision
from sre_agent.tools import PENDING, Incident, Toolbox, Trace


class FakeGitHub:
    def __init__(self, comments_after_issue=(), perms=None):
        self.issues, self.comments_posted, self.closed = [], [], []
        self.queued = list(comments_after_issue)
        self.perms = perms or {"owner": "admin"}

    def create_issue(self, title, body, labels):
        self.issues.append({"title": title, "body": body + "\n\n" + MARKER, "labels": labels})
        return {"number": 7, "html_url": "https://github.com/o/r/issues/7"}

    def comments(self, number):
        return self.queued

    def comment(self, number, body):
        self.comments_posted.append(body)
        self.queued.append({"id": 1000 + len(self.queued), "user": {"login": "owner", "type": "User"}, "body": body + MARKER})

    def permission(self, user):
        return self.perms.get(user, "none")

    def close(self, number):
        self.closed.append(number)


def c(i, user, body, kind="User"):
    return {"id": i, "user": {"login": user, "type": kind}, "body": body}


def test_only_write_access_humans_can_approve_and_agent_comments_are_ignored():
    gh = FakeGitHub([
        c(1, "owner", f"/approve\n{MARKER}"),          # the agent's own text: ignored
        c(2, "renovate[bot]", "/approve", "Bot"),       # bots: ignored
        c(3, "stranger", "/approve"),                   # no write access: ignored
        c(4, "owner", "looks right\n/reject"),          # the real decision
    ], perms={"owner": "admin", "stranger": "read"})
    d = wait_for_decision(gh, 7, timeout=0, sleep=lambda s: None)
    assert d is not None and d.approved is False and d.by == "owner"


def test_wait_times_out_without_a_decision():
    clock = iter(range(0, 1000, 10))
    assert wait_for_decision(FakeGitHub([c(1, "owner", "what is this?")]), 7, timeout=30,
                             sleep=lambda s: None, now=lambda: next(clock)) is None


def _investigation(action="restart"):
    def investigate(inc, approver):
        cfg = AgentConfig(evidence_gate=False)
        trace = Trace(inc, agent="scripted")
        tb = Toolbox(cfg, inc, trace, approver, metrics=object())
        tb.propose_remediation("payments", action, "RSS 900 MB and climbing")
        tb.submit_diagnosis("payments", "memory_leak", "leak in payments", 0.9)
        return trace
    return investigate


def test_fix_waits_for_approval_then_runs_and_issue_closes(monkeypatch):
    import sre_agent.incident as inc_mod
    ran = []
    monkeypatch.setattr(inc_mod, "execute_remediation", lambda cfg, s, a: ran.append((s, a)) or {"ok": True})
    monkeypatch.setattr(inc_mod, "verify_recovery", lambda *a, **k: (True, {"error_rate_5xx": 0.0}))
    gh = FakeGitHub([c(5, "owner", "/approve")])
    out = run_incident(Incident("i1", "payments: memory usage climbing", time.time() - 30), _investigation(),
                       AgentConfig(evidence_gate=False), gh, approve_timeout=0, poll=0)
    assert ran == [("payments", "restart")]
    assert "payments" in gh.issues[0]["title"] and "/approve" in gh.issues[0]["body"]
    assert out["outcome"].startswith("resolved") and gh.closed == [7]
    stages = [e["stage"] for e in out["timeline"]]
    for s in ("detected", "investigation started", "fix proposed", "root cause identified", "ticket opened",
              "fix approved", "fix applied", "resolved"):
        assert s in stages
    assert stages.index("ticket opened") < stages.index("fix approved") < stages.index("fix applied")
    assert "Timeline" in gh.comments_posted[-1]


def test_rejected_fix_never_runs(monkeypatch):
    import sre_agent.incident as inc_mod
    monkeypatch.setattr(inc_mod, "execute_remediation", lambda *a: (_ for _ in ()).throw(AssertionError("ran")))
    gh = FakeGitHub([c(5, "owner", "/reject not now")])
    out = run_incident(Incident("i2", "alert", time.time()), _investigation(), AgentConfig(evidence_gate=False), gh, approve_timeout=0, poll=0)
    assert out["outcome"].startswith("rejected") and gh.closed == []
    assert out["remediations"][0]["approved"] is False


def test_pending_fix_is_held_and_a_second_proposal_is_refused():
    inc = Incident("i3", "alert", time.time())
    trace = Trace(inc, agent="t")
    tb = Toolbox(AgentConfig(evidence_gate=False), inc, trace, lambda p: PENDING, metrics=object())
    first = tb.propose_remediation("users", "restart", "r")
    assert first["status"] == "pending_approval" and trace.remediations[0]["approved"] is None
    assert "error" in tb.propose_remediation("orders", "restart", "r")
    assert "Proposed fix" in issue_body(trace, trace.remediations[0])


def test_verify_recovery_uses_the_real_health_status(monkeypatch):
    import sre_agent.incident as inc_mod

    class M:
        def summary(self, service):
            return {"error_rate_5xx": 0.0, "db_pool": {"waiting": 0}}
    monkeypatch.setattr(inc_mod.telemetry, "health", lambda cfg, s: {"status": "up", "version": "v1"})
    ok, _ = inc_mod.verify_recovery(AgentConfig(evidence_gate=False), "users", timeout=0, metrics=M(), sleep=lambda s: None)
    assert ok
    monkeypatch.setattr(inc_mod.telemetry, "health", lambda cfg, s: {"status": "unreachable (ConnectError)"})
    ok, _ = inc_mod.verify_recovery(AgentConfig(evidence_gate=False), "users", timeout=0, metrics=M(), sleep=lambda s: None)
    assert not ok
