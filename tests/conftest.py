import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
sys.path.insert(0, str(ROOT / "agent"))


def _db_up() -> bool:
    try:
        import psycopg
        dsn = os.getenv("DB_DSN", "postgresql://sre:sre@localhost:5432/shop")
        psycopg.connect(dsn, connect_timeout=2).close()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def stack(tmp_path_factory):
    """The three services as local processes. Reuses an already-running stack if one answers."""
    import httpx
    from stack import LocalStack, base_url
    try:
        httpx.get(f"{base_url('users')}/health", timeout=1)
        yield None  # someone else's stack is up; use it
        return
    except httpx.HTTPError:
        pass
    if not _db_up():
        pytest.skip("Postgres not reachable; start it to run integration tests")
    s = LocalStack(log_dir=str(tmp_path_factory.mktemp("logs")))
    s.start()
    yield s
    s.stop()
