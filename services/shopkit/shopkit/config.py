import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    service: str
    version: str = field(default_factory=lambda: os.getenv("APP_VERSION", "v1.4.2"))
    db_dsn: str = field(default_factory=lambda: os.getenv("DB_DSN", "postgresql://sre:sre@localhost:5432/shop"))
    log_dir: str = field(default_factory=lambda: os.getenv("LOG_DIR", "./logs"))
    admin_token: str = field(default_factory=lambda: os.getenv("ADMIN_TOKEN", "local-admin-token"))
    # Ops token: restart/rollback only. The agent gets this one, never the admin (chaos) token.
    ops_token: str = field(default_factory=lambda: os.getenv("OPS_TOKEN", "local-ops-token"))
    users_url: str = field(default_factory=lambda: os.getenv("USERS_URL", "http://localhost:8001"))
    payments_url: str = field(default_factory=lambda: os.getenv("PAYMENTS_URL", "http://localhost:8003"))
    # Where deploy state survives a process/container restart (unset: in memory only).
    state_dir: str | None = field(default_factory=lambda: os.getenv("STATE_DIR") or None)
    db_pool_max: int = field(default_factory=lambda: int(os.getenv("DB_POOL_MAX", "5")))
    db_pool_timeout: float = field(default_factory=lambda: float(os.getenv("DB_POOL_TIMEOUT", "2.0")))
