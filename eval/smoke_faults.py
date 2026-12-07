"""Smoke-test every fault against a running stack: inject, drive traffic, check the signal, apply the fix.

Run with the stack up (python eval/stack.py, or docker compose up):
    python eval/smoke_faults.py
"""
import concurrent.futures as cf
import random
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stack import SERVICES, admin, base_url  # noqa: E402


def traffic(seconds: float, workers: int = 8) -> dict:
    """Mixed shop traffic; returns status-code counts per service hit directly."""
    counts: dict[str, int] = {}
    end = time.time() + seconds

    def worker():
        with httpx.Client(timeout=5) as c:
            while time.time() < end:
                kind = random.random()
                try:
                    if kind < 0.5:
                        r = c.post(f"{base_url('orders')}/orders", json={"user_id": random.randint(1, 200), "amount": 9.99})
                    elif kind < 0.8:
                        r = c.get(f"{base_url('users')}/users/{random.randint(1, 200)}")
                    else:
                        r = c.get(f"{base_url('orders')}/orders/{random.randint(1, 50)}")
                    key = str(r.status_code)
                except httpx.HTTPError as exc:
                    key = type(exc).__name__
                counts[key] = counts.get(key, 0) + 1

    with cf.ThreadPoolExecutor(workers) as pool:
        for f in [pool.submit(worker) for _ in range(workers)]:
            f.result()
    return counts


def metric(service: str, name: str) -> float:
    text = httpx.get(f"{base_url(service)}/metrics", timeout=5).text
    total = 0.0
    for line in text.splitlines():
        if line.startswith(name + " ") or line.startswith(name + "{"):
            total += float(line.rsplit(" ", 1)[1])
    return total


def reset_all():
    for s in SERVICES:
        admin(s, "POST", "/admin/reset")


def check(name: str, ok: bool, detail: str) -> bool:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    return ok


def main() -> int:
    results = []
    reset_all()
    print("baseline traffic:", traffic(3))

    print("memory_leak on users")
    rss0 = metric("users", "process_resident_memory_bytes")
    admin("users", "POST", "/admin/chaos", {"fault": "memory_leak"})
    traffic(4)
    rss1 = metric("users", "process_resident_memory_bytes")
    results.append(check("rss grows", rss1 - rss0 > 50e6, f"{rss0/1e6:.0f}MB -> {rss1/1e6:.0f}MB"))
    admin("users", "POST", "/admin/restart")
    results.append(check("restart clears fault", admin("users", "GET", "/admin/chaos")["fault"] is None, "fault cleared"))

    print("cpu_hog on payments")
    admin("payments", "POST", "/admin/chaos", {"fault": "cpu_hog"})
    cpu0 = metric("payments", "process_cpu_seconds_total")
    c = traffic(4)
    cpu1 = metric("payments", "process_cpu_seconds_total")
    results.append(check("cpu climbs", cpu1 - cpu0 > 1.0, f"{cpu1-cpu0:.2f} cpu-s in 4s, traffic {c}"))
    admin("payments", "POST", "/admin/restart")

    print("db_conn_leak on orders")
    admin("orders", "POST", "/admin/chaos", {"fault": "db_conn_leak"})
    c = traffic(5)
    in_use = metric("orders", "db_pool_in_use")
    results.append(check("pool exhausted", in_use >= 5, f"in_use={in_use}, traffic {c}"))
    results.append(check("errors appear", c.get("500", 0) > 0, f"500s={c.get('500', 0)}"))
    r = admin("orders", "POST", "/admin/restart")
    results.append(check("restart releases", r["released_connections"] >= 5 and metric("orders", "db_pool_in_use") == 0, str(r)))

    print("bad_deploy on payments")
    admin("payments", "POST", "/admin/chaos", {"fault": "bad_deploy"})
    c = traffic(4)
    info = httpx.get(f"{base_url('payments')}/admin/info").json()
    results.append(check("version bumped", info["version"] == "v1.5.0", info["version"]))
    results.append(check("orders sees 502s", c.get("502", 0) > 0, f"traffic {c}"))
    admin("payments", "POST", "/admin/restart")
    results.append(check("restart does NOT fix", admin("payments", "GET", "/admin/chaos")["fault"] == "bad_deploy", "still bad"))
    admin("payments", "POST", "/admin/rollback")
    results.append(check("rollback fixes", admin("payments", "GET", "/admin/chaos")["fault"] is None
                         and httpx.get(f"{base_url('payments')}/health").json()["version"] == "v1.4.2", "rolled back"))

    print("unavailable on users")
    admin("users", "POST", "/admin/chaos", {"fault": "unavailable"})
    c = traffic(3)
    code = httpx.get(f"{base_url('users')}/metrics").status_code
    results.append(check("metrics scrape fails", code == 503, f"/metrics -> {code}, traffic {c}"))
    admin("users", "POST", "/admin/restart")
    results.append(check("restart fixes", httpx.get(f"{base_url('users')}/health").status_code == 200, "healthy"))

    print("slow_db on all")
    for s in SERVICES:
        admin(s, "POST", "/admin/chaos", {"fault": "slow_db", "params": {"delay_s": 0.4}})
    t = time.perf_counter()
    httpx.get(f"{base_url('users')}/users/3", timeout=10)
    dt = time.perf_counter() - t
    results.append(check("queries slow", dt > 0.35, f"GET /users took {dt:.2f}s"))
    reset_all()

    print("control")
    c = traffic(3)
    results.append(check("healthy after reset", all(k in ("200", "201", "404") for k in c), str(c)))

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
