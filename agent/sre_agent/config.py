"""Agent configuration. Read from the environment (and a gitignored .env file); never from code."""
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env loader: KEY=VALUE lines, existing environment wins."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.split(" #", 1)[0].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# What the agent knows about the system: the service catalog. Static, like a real service registry.
SERVICES = ["users", "orders", "payments"]
DEFAULT_PORTS = {"users": 8001, "orders": 8002, "payments": 8003}
DEPENDENCIES = {
    "orders": ["users", "payments", "postgres"],
    "users": ["postgres"],
    "payments": ["postgres"],
    "postgres": [],
}

FAULT_TYPES = ["memory_leak", "cpu_saturation", "db_connection_leak", "bad_deploy", "service_down", "db_slow", "none"]
ACTIONS = ["restart", "rollback", "escalate", "none"]


def _urls() -> dict[str, str]:
    return {
        s: os.getenv(f"{s.upper()}_URL") or f"http://{os.getenv(f'{s.upper()}_HOST', 'localhost')}:{DEFAULT_PORTS[s]}"
        for s in SERVICES
    }


@dataclass
class AgentConfig:
    service_urls: dict[str, str] = field(default_factory=_urls)
    # Restart/rollback only. The agent never holds the admin credential that unlocks fault injection.
    ops_token: str = field(default_factory=lambda: os.getenv("OPS_TOKEN", "local-ops-token"))
    log_dir: str = field(default_factory=lambda: os.getenv("LOG_DIR", str(ROOT / "logs")))
    prometheus_url: str | None = field(default_factory=lambda: os.getenv("PROMETHEUS_URL") or None)
    sample_seconds: float = field(default_factory=lambda: float(os.getenv("METRICS_SAMPLE_SECONDS", "2.0")))
    # Check every fix and every "nothing is wrong" against the telemetry (evidence.py). Off only to measure its effect.
    evidence_gate: bool = field(default_factory=lambda: os.getenv("EVIDENCE_GATE", "1") != "0")
    # Give the LLM agent a lookup of similar past incidents (history.py). Off until it is shown to help.
    past_incidents: bool = field(default_factory=lambda: os.getenv("PAST_INCIDENTS", "0") == "1")
    rss_limit_mb: float = field(default_factory=lambda: float(os.getenv("RSS_LIMIT_MB", "150")))
    max_steps: int = field(default_factory=lambda: int(os.getenv("AGENT_MAX_STEPS", "16")))
    # How "restart" is carried out: "docker" restarts the service's container (Docker Compose stack);
    # "http" calls the service's simulated in-process restart (plain-process stack used by tests);
    # "k8s" does a rollout restart of the service's Deployment (deploy/k8s, needs a kubeconfig or in-cluster account).
    remediation_backend: str = field(default_factory=lambda: os.getenv("REMEDIATION_BACKEND", "http"))
    k8s_namespace: str = field(default_factory=lambda: os.getenv("K8S_NAMESPACE", "ai-sre-agent"))
    compose_project: str = field(default_factory=lambda: os.getenv("COMPOSE_PROJECT_NAME", "ai-sre-agent"))
