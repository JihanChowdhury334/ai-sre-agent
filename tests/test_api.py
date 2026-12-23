"""The incident API: who may do what, one decision per incident, and nothing runs on stale evidence."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from sre_agent import api, telemetry, tools
from sre_agent.api import Desk, create_app
from sre_agent.config import AgentConfig
from sre_agent.store import Store
from sre_agent.tools import PENDING, Toolbox, Trace
from test_evidence import FakeMetrics

KEY = {"X-Approver-Token": "secret"}
HOT, CALM = {"users": {"cpu_cores_used": 0.6}}, {}


class Shop:
    """The fake shop: metrics the test can change, and a record of the fixes that ran."""

    def __init__(self):
        self.now, self.ran = HOT, []

    def fix(self, cfg, service, action):
        self.ran.append((action, service))
        self.now = CALM
        return {"ok": True}


@pytest.fixture
def shop(monkeypatch):
    s = Shop()
    monkeypatch.setattr(telemetry, "health", lambda cfg, name: {"status": "up"})
    monkeypatch.setattr(telemetry, "recent_deploys", lambda cfg, since, name=None: {name: {"deploys_in_window": []}})
    monkeypatch.setattr(tools, "execute_remediation", s.fix)
    monkeypatch.setattr(api, "execute_remediation", s.fix)
    return s


@pytest.fixture
def client(shop, tmp_path):
    cfg = AgentConfig(log_dir=str(tmp_path))

    def agent(inc):
        trace = Trace(inc, "fake")
        box = Toolbox(cfg, inc, trace, lambda _p: PENDING, FakeMetrics(**shop.now))
        if "crash" in inc.alert:
            raise RuntimeError("model API is down")
        if shop.now is CALM or "dismiss" in inc.alert:
            for _ in range(2):
                box.call("submit_diagnosis", {"root_cause_service": "none", "fault_type": "none"})
        else:
            box.call("propose_remediation", {"service": "users", "action": "restart", "reason": "CPU"})
            box.call("submit_diagnosis", {"root_cause_service": "users", "fault_type": "cpu_saturation"})
        return trace
    desk = Desk(cfg, Store(str(tmp_path / "i.db")), {"baseline": agent, "llm": agent}, verify_timeout=0,
                make_metrics=lambda _cfg: FakeMetrics(**shop.now))
    with TestClient(create_app(desk, "secret")) as c:
        c.desk = desk
        yield c


def settle(client, incident_id, *busy):
    for _ in range(200):
        got = client.get(f"/api/incidents/{incident_id}").json()
        if got["status"] not in ("investigating", "applying", *busy):
            return got
        time.sleep(0.01)
    raise AssertionError(got)


def opened(client, alert="users: slow"):
    return settle(client, client.post("/api/incidents", json={"alert": alert}, headers=KEY).json()["id"])


def decide(client, incident_id, approve=True, headers=KEY):
    return client.post(f"/api/incidents/{incident_id}/decision", json={"approve": approve, "by": "jihan"}, headers=headers)


def test_the_agent_waits_and_an_approved_fix_runs_and_is_verified(client, shop):
    inc = opened(client)
    assert inc["status"] == "awaiting_approval" and inc["proposal"]["action"] == "restart" and shop.ran == []
    assert decide(client, inc["id"]).status_code == 200
    done = settle(client, inc["id"])
    assert done["status"] == "resolved" and done["decided_by"] == "jihan" and shop.ran == [("restart", "users")]


def test_writes_need_the_token_and_reads_do_not(client, shop):
    assert client.post("/api/incidents", json={"alert": "users: slow"}).status_code == 401
    inc = opened(client)
    assert decide(client, inc["id"], headers={"X-Approver-Token": "wrong"}).status_code == 401
    assert client.get("/api/incidents").json()[0]["id"] == inc["id"] and shop.ran == []


def test_without_a_configured_token_nobody_can_approve(client):
    locked = TestClient(create_app(client.desk, None))
    assert locked.post("/api/incidents", json={"alert": "users: slow"}, headers=KEY).status_code == 503


def test_rejecting_changes_nothing(client, shop):
    inc = opened(client)
    assert decide(client, inc["id"], approve=False).json()["status"] == "rejected"
    assert shop.ran == [] and decide(client, inc["id"]).status_code == 409


def test_twenty_simultaneous_approvals_run_the_fix_once(client, shop):
    inc = opened(client)
    codes, gate = [], threading.Barrier(20)

    def click():
        gate.wait()
        codes.append(decide(client, inc["id"]).status_code)
    threads = [threading.Thread(target=click) for _ in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    settle(client, inc["id"])
    assert sorted(codes) == [200] + [409] * 19 and shop.ran == [("restart", "users")]


def test_a_fix_approved_after_the_service_recovered_is_not_run(client, shop):
    inc = opened(client)
    shop.now = CALM
    decide(client, inc["id"])
    done = settle(client, inc["id"])
    assert done["status"] == "outdated" and shop.ran == [] and "no longer supports" in done["outcome"]


def test_a_repeated_alert_joins_the_open_incident(client):
    inc = opened(client)
    again = client.post("/api/incidents", json={"alert": "users: slow"}, headers=KEY)
    assert again.status_code == 200 and again.json()["id"] == inc["id"]
    decide(client, inc["id"], approve=False)
    assert client.post("/api/incidents", json={"alert": "users: slow"}, headers=KEY).status_code == 202


def test_outcomes_without_a_fix(client, shop):
    assert opened(client, "dismiss this")["status"] == "needs_review"
    crashed = opened(client, "crash please")
    assert crashed["status"] == "failed" and "model API is down" in crashed["outcome"]
    shop.now = CALM
    assert opened(client, "a false alarm")["status"] == "no_fault"


def test_bad_requests(client):
    assert client.post("/api/incidents", json={"alert": ""}, headers=KEY).status_code == 422
    assert client.get("/api/incidents/nope").status_code == 404
    assert client.get("/api/incidents?limit=0").status_code == 422


def test_services_show_live_signals(client):
    body = client.get("/api/services").json()
    assert body["services"]["users"]["signals"][0]["fault"] == "cpu_saturation"
    assert body["services"]["orders"]["signals"] == []


def test_incidents_survive_a_restart_and_running_work_is_marked(tmp_path):
    path = str(tmp_path / "i.db")
    first = Store(path)
    waiting, running = first.create("a", "baseline")[0], first.create("b", "baseline")[0]
    first.claim(waiting["id"], "investigating", "awaiting_approval", proposal={"action": "restart"})
    second = Store(path)
    assert second.close_interrupted() == 1
    assert second.get(waiting["id"])["proposal"] == {"action": "restart"}
    assert second.get(running["id"])["status"] == "failed"
