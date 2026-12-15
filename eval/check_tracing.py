"""Check that one customer order becomes one trace across orders, users, payments and Postgres.

Needs the stack with tracing on (standard library only, so it also runs on a bare CI runner):
    docker compose -f docker-compose.yml -f docker-compose.tracing.yml up -d --build
    python eval/check_tracing.py
Exits 1 if the trace is missing or incomplete.
"""
import json
import sys
import time
import urllib.request

ORDERS = "http://localhost:8002"
JAEGER = "http://localhost:16686"
WANT_SERVICES = {"orders", "users", "payments"}


def get(url: str):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return json.load(resp)


def place_order() -> dict:
    req = urllib.request.Request(f"{ORDERS}/orders", data=json.dumps({"user_id": 1, "amount": 9.99}).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def describe(trace: dict) -> tuple[set[str], set[str], set[str]]:
    """The services in a Jaeger trace, the names of their spans, and the SQL statement types it ran."""
    services = {p["serviceName"] for p in trace["processes"].values()}
    names = {s["operationName"] for s in trace["spans"]}
    sql = {s["operationName"] for s in trace["spans"]
           if any(t["key"] == "db.system" or t["key"] == "db.system.name" for t in s["tags"])}
    return services, names, sql


def find_order_trace(since_us: int) -> dict | None:
    data = get(f"{JAEGER}/api/traces?service=orders&operation=POST%20%2Forders&limit=20&start={since_us}")["data"]
    return max(data, key=lambda t: len(t["spans"]), default=None)


def main() -> int:
    since_us = int(time.time() * 1e6)
    order = place_order()
    print(f"placed order {order}")
    trace = None
    for _ in range(30):  # spans are exported in batches, give them a few seconds
        time.sleep(1)
        trace = find_order_trace(since_us)
        if trace and WANT_SERVICES <= describe(trace)[0] and describe(trace)[2]:
            break
    if not trace:
        print("FAIL: no trace for POST /orders reached Jaeger")
        return 1
    services, names, sql = describe(trace)
    print(f"trace {trace['traceID']}: {len(trace['spans'])} spans from {sorted(services)}; SQL spans {sorted(sql)}")
    missing = WANT_SERVICES - services
    if missing or not sql:
        print(f"FAIL: missing services {sorted(missing)}" if missing else "FAIL: no database spans")
        return 1
    print("OK: one order is one trace across orders, users, payments and Postgres")
    return 0


if __name__ == "__main__":
    sys.exit(main())
