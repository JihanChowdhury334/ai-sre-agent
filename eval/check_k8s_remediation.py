"""Check the agent's Kubernetes restart on a real cluster (the shop deployed with kubectl apply -k deploy/).

    python eval/check_k8s_remediation.py        # needs kubectl pointed at the cluster

1. RBAC: the agent's service account may get and patch the three shop Deployments, and nothing else checked
   here (no pod deletes, no exec, no secrets, no Postgres).
2. A memory leak is cleared by the restart: new pod, fresh process. The restart runs with the agent's own
   service account token, so it also proves that account is enough.
3. A bad release is NOT undone by a restart (its state is on a volume claim), and the rollback fixes it.
Exits 1 on the first failure. The checker itself (not the agent) injects and reads the faults.
"""
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from sre_agent.config import AgentConfig  # noqa: E402
from sre_agent.tools import restart_deployment  # noqa: E402

NS, SA, SVC, PORT = "ai-sre-agent", "sre-agent", "orders", 18002
ADMIN = {"x-admin-token": "local-admin-token"}
OPS = {"x-admin-token": "local-ops-token"}
URL = f"http://127.0.0.1:{PORT}"


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", "-n", NS, *args], capture_output=True, text=True).stdout.strip()


def check(ok: bool, what: str) -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {what}", flush=True)
    if not ok:
        sys.exit(1)


class PortForward:
    """kubectl port-forward to the orders Service. It sticks to one pod, so open a new one after each restart."""

    def __enter__(self):
        self.proc = subprocess.Popen(["kubectl", "-n", NS, "port-forward", f"svc/{SVC}", f"{PORT}:8002"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            try:
                if httpx.get(f"{URL}/health", timeout=1).status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise RuntimeError("port-forward to orders did not come up")

    def __exit__(self, *exc):
        self.proc.terminate()
        self.proc.wait(timeout=10)


def agent_api():
    """An AppsV1Api that authenticates as the agent's service account, not as the cluster admin."""
    from kubernetes import client, config
    token = subprocess.run(["kubectl", "-n", NS, "create", "token", SA], capture_output=True, text=True,
                           check=True).stdout.strip()
    admin = client.Configuration()
    config.load_kube_config(client_configuration=admin)
    cfg = client.Configuration()
    cfg.host, cfg.ssl_ca_cert, cfg.verify_ssl = admin.host, admin.ssl_ca_cert, admin.verify_ssl
    cfg.api_key = {"authorization": f"Bearer {token}"}
    return client.AppsV1Api(client.ApiClient(cfg))


def pod() -> str:
    return kubectl("get", "pods", "-l", f"app={SVC}", "--field-selector=status.phase=Running", "-o", "name")


def main() -> None:
    who = f"--as=system:serviceaccount:{NS}:{SA}"
    for verb, resource, allowed in [("patch", "deployments/orders", "yes"), ("get", "deployments/payments", "yes"),
                                    ("patch", "deployments/postgres", "no"), ("delete", "pods", "no"),
                                    ("create", "pods/exec", "no"), ("get", "secrets", "no"),
                                    ("delete", "deployments/orders", "no")]:
        check(kubectl("auth", "can-i", verb, resource, who) == allowed, f"agent may {verb} {resource}: {allowed}")

    api, cfg = agent_api(), AgentConfig()

    with PortForward():
        httpx.post(f"{URL}/admin/chaos", headers=ADMIN, json={"fault": "memory_leak", "params": {}}).raise_for_status()
        check(httpx.get(f"{URL}/admin/chaos", headers=ADMIN).json()["fault"] == "memory_leak", "memory leak injected")
    before = pod()
    out = restart_deployment(cfg, SVC, api=api)
    check(out["ok"], f"restart as the agent: {out['detail']}")
    with PortForward():
        check(pod() != before, f"new pod ({before} -> {pod()})")
        check(httpx.get(f"{URL}/admin/chaos", headers=ADMIN).json()["fault"] is None, "memory leak gone after restart")

        httpx.post(f"{URL}/admin/chaos", headers=ADMIN, json={"fault": "bad_deploy", "params": {}}).raise_for_status()
        check(httpx.get(f"{URL}/health").json()["version"] == "v1.5.0", "bad release v1.5.0 deployed")
    out = restart_deployment(cfg, SVC, api=api)
    check(out["ok"], f"restart as the agent: {out['detail']}")
    with PortForward():
        check(httpx.get(f"{URL}/health").json()["version"] == "v1.5.0", "restart did NOT undo the bad release")
        check(httpx.get(f"{URL}/admin/chaos", headers=ADMIN).json()["fault"] == "bad_deploy", "bad release still failing")
        r = httpx.post(f"{URL}/admin/rollback", headers=OPS)
        check(r.status_code == 200 and httpx.get(f"{URL}/health").json()["version"] != "v1.5.0",
              f"rollback fixed it: {r.json()}")
        httpx.post(f"{URL}/admin/reset", headers=ADMIN)
    print("OK: Kubernetes restart clears runtime faults, keeps the deployed version, and needs only get + patch")


if __name__ == "__main__":
    main()
