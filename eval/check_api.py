"""End-to-end check of the incident API on a running stack: inject a bad release, open an incident over HTTP,
approve the proposed fix, and see it resolved. Uses only the standard library (CI runs it on the host).

    python eval/check_api.py            # needs the shop and the API (docker compose up)
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

API = os.getenv("API_URL", "http://localhost:8300")
KEY = {"X-Approver-Token": os.getenv("APPROVER_TOKEN", "local-approver-token")}
ADMIN = {"x-admin-token": os.getenv("ADMIN_TOKEN", "local-admin-token")}
PAYMENTS, ORDERS = "http://localhost:8003", "http://localhost:8002"


def call(url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 30) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def traffic(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            call(f"{ORDERS}/orders", {"user_id": 1, "amount": 9.99}, timeout=3)
        except (urllib.error.URLError, TimeoutError):
            pass  # failed orders are the point
        time.sleep(0.1)


def wait(incident_id: str, busy: str, timeout: float = 150) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        incident = call(f"{API}/api/incidents/{incident_id}")
        if incident["status"] != busy:
            return incident
        time.sleep(1)
    raise SystemExit(f"FAIL: still {busy} after {timeout:.0f}s")


def main() -> int:
    stop = threading.Event()
    threading.Thread(target=traffic, args=(stop,), daemon=True).start()
    try:
        call(f"{PAYMENTS}/admin/chaos", {"fault": "bad_deploy", "params": {}}, ADMIN)
        time.sleep(35)  # one full Prometheus rate window
        opened = call(f"{API}/api/incidents", {"alert": f"payments: errors after a release ({int(time.time())})"}, KEY)
        incident = wait(opened["id"], "investigating")
        print("investigated:", incident["status"], incident["diagnosis"], incident["proposal"])
        if incident["status"] != "awaiting_approval" or incident["proposal"]["action"] != "rollback":
            print("FAIL: expected a rollback waiting for approval")
            return 1
        call(f"{API}/api/incidents/{opened['id']}/decision", {"approve": True, "by": "ci"}, KEY)
        done = wait(opened["id"], "applying")
        print("after approval:", done["status"], "-", done["outcome"])
        return 0 if done["status"] == "resolved" else 1
    finally:
        stop.set()
        call(f"{PAYMENTS}/admin/reset", {}, ADMIN)


if __name__ == "__main__":
    sys.exit(main())
