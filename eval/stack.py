"""Start and stop the shop services as local processes (no Docker needed).

Used by the eval runner and CI. With Docker Compose the same ports and endpoints are used,
so everything else (agent, load generator, runner) works the same either way.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {"users": 8001, "orders": 8002, "payments": 8003}
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "local-admin-token")
OPS_TOKEN = os.getenv("OPS_TOKEN", "local-ops-token")


def base_url(service: str) -> str:
    host = os.getenv(f"{service.upper()}_HOST", "localhost")
    return f"http://{host}:{SERVICES[service]}"


class LocalStack:
    def __init__(self, log_dir: str | None = None):
        self.log_dir = log_dir or str(ROOT / "logs")
        self.procs: dict[str, subprocess.Popen] = {}

    def start(self) -> None:
        os.makedirs(self.log_dir, exist_ok=True)
        for name, port in SERVICES.items():
            env = {
                **os.environ,
                "PYTHONPATH": f"{ROOT / 'services' / 'shopkit'}{os.pathsep}{ROOT / 'services' / name}",
                "LOG_DIR": self.log_dir,
                "ADMIN_TOKEN": ADMIN_TOKEN,
                "OPS_TOKEN": OPS_TOKEN,
                "USERS_URL": base_url("users"),
                "PAYMENTS_URL": base_url("payments"),
            }
            out = open(os.path.join(self.log_dir, f"{name}.stdout"), "w")
            if name == "orders" and os.getenv("ORDERS_IMPL") == "java":
                # Phase 2: the Spring Boot port of orders (build with: mvn -f services/orders-java package)
                jar = ROOT / "services" / "orders-java" / "target" / "orders.jar"
                dsn = env.get("DB_DSN", "postgresql://sre:sre@localhost:5432/shop")
                env |= {"PORT": str(port), "JDBC_URL": "jdbc:" + dsn.replace("sre:sre@", "")}
                cmd = ["java", "-Xmx1g", "-jar", str(jar)]
            else:
                cmd = [sys.executable, "-m", "uvicorn", "app:app", "--port", str(port), "--workers", "1", "--log-level", "warning"]
            self.procs[name] = subprocess.Popen(cmd, cwd=ROOT / "services" / name if name != "orders" or "java" not in cmd else ROOT,
                                                env=env, stdout=out, stderr=subprocess.STDOUT)
            # users seeds the tables the others read, so let it come up first
            if name == "users":
                wait_healthy(["users"])
        wait_healthy(list(SERVICES))

    def stop(self) -> None:
        for proc in self.procs.values():
            proc.terminate()
        for proc in self.procs.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()


def wait_healthy(names: list[str], timeout: float = 90) -> None:
    deadline = time.time() + timeout
    pending = set(names)
    while pending and time.time() < deadline:
        for name in list(pending):
            try:
                if httpx.get(f"{base_url(name)}/health", timeout=1).status_code == 200:
                    pending.discard(name)
            except httpx.HTTPError:
                pass
        if pending:
            time.sleep(0.5)
    if pending:
        raise RuntimeError(f"services not healthy: {sorted(pending)}")


def restart_containers(names: list[str], project: str | None = None) -> None:
    """Docker Compose stack: restart service containers for real (fresh process and memory), in parallel."""
    import docker

    project = project or os.getenv("COMPOSE_PROJECT_NAME", "ai-sre-agent")
    client = docker.from_env()
    containers = [c for n in names for c in client.containers.list(
        all=True, filters={"label": [f"com.docker.compose.project={project}", f"com.docker.compose.service={n}"]})]
    threads = [threading.Thread(target=c.restart, kwargs={"timeout": 5}) for c in containers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wait_healthy(names)


def admin(service: str, method: str, path: str, json: dict | None = None, attempts: int = 3) -> dict:
    for i in range(attempts):
        try:
            resp = httpx.request(method, f"{base_url(service)}{path}", json=json,
                                 headers={"x-admin-token": ADMIN_TOKEN}, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except httpx.TransportError:
            if i == attempts - 1:
                raise
            time.sleep(2)


if __name__ == "__main__":
    import signal

    # Turn SIGTERM (e.g. pkill) into a clean exit so the uvicorn children get stopped too.
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    with LocalStack() as stack:
        print("shop running:", {n: base_url(n) for n in SERVICES}, "(Ctrl+C to stop)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
