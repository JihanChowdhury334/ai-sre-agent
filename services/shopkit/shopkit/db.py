"""Postgres access through a small connection pool, with chaos hooks for slow queries and leaked connections."""
import logging
import time

from psycopg_pool import ConnectionPool

from .chaos import ChaosState
from .logs import log


class Database:
    def __init__(self, dsn: str, max_size: int, timeout: float, chaos: ChaosState, logger: logging.Logger):
        self.pool = ConnectionPool(dsn, min_size=1, max_size=max_size, timeout=timeout, open=True)
        self.max_size = max_size
        self.timeout = timeout
        self.chaos = chaos
        self.logger = logger
        self.observe = lambda seconds: None  # set by the app to feed the db_query_duration_seconds histogram

    def _maybe_leak(self) -> None:
        if self.chaos.is_("db_conn_leak"):
            # Check a connection out and never give it back.
            conn = self.pool.getconn(timeout=self.timeout)
            if not self.chaos.is_("db_conn_leak"):  # fault cleared while we waited: give it back
                self.pool.putconn(conn)
                return
            self.chaos.leaked_conns.append(conn)
            log(self.logger, logging.DEBUG, "connection checked out", pool_in_use=self.in_use())

    SLOW_QUERY_S = 0.25

    def execute(self, sql: str, params: tuple = (), fetch: str | None = None):
        self._maybe_leak()
        with self.pool.connection(timeout=self.timeout) as conn:
            start = time.perf_counter()
            if self.chaos.is_("slow_db"):
                conn.execute("SELECT pg_sleep(%s)", (self.chaos.param("delay_s", 0.6),))
            cur = conn.execute(sql, params)
            result = cur.fetchone() if fetch == "one" else cur.fetchall() if fetch == "all" else None
            took = time.perf_counter() - start
            self.observe(took)
            if took > self.SLOW_QUERY_S:
                log(self.logger, logging.WARNING, "slow query", duration_ms=round(took * 1000), sql=sql.split()[0])
            return result

    def release_leaked(self) -> int:
        count = 0
        while self.chaos.leaked_conns:
            conn = self.chaos.leaked_conns.pop()
            try:
                self.pool.putconn(conn)
                count += 1
            except Exception:  # noqa: BLE001 - best effort during "restart"
                pass
        return count

    def in_use(self) -> int:
        stats = self.pool.get_stats()
        return stats.get("pool_size", 0) - stats.get("pool_available", 0)

    def waiting(self) -> int:
        return self.pool.get_stats().get("requests_waiting", 0)
