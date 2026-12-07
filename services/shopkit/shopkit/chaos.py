"""Fault injection state for one service.

The eval runner turns faults on through the token-protected /admin/chaos endpoint.
The agent never sees this state; it has to infer the fault from metrics, logs and deploys.
"""
import threading
import ctypes
import ctypes.util
import gc
import time
from dataclasses import dataclass, field

FAULTS = {
    "memory_leak",      # each request leaks memory, RSS climbs
    "cpu_hog",          # each request burns CPU, latency climbs
    "db_conn_leak",     # each request leaks a DB connection until the pool is exhausted
    "slow_db",          # every query waits on the database (injected into all services for a db-wide incident)
    "bad_deploy",       # a new version ships that fails a share of requests
    "unavailable",      # the service is down: 503 on everything, health check fails
}

STABLE_VERSION_DEFAULT = "v1.4.2"


try:  # glibc only; elsewhere freed memory is simply left to the allocator
    _LIBC = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
    _LIBC.malloc_trim
except (OSError, AttributeError):
    _LIBC = None


@dataclass
class ChaosState:
    fault: str | None = None
    params: dict = field(default_factory=dict)
    started_at: float | None = None
    leaked_memory: list = field(default_factory=list)
    leaked_conns: list = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def set(self, fault: str, params: dict | None = None) -> None:
        if fault not in FAULTS:
            raise ValueError(f"unknown fault {fault!r}")
        with self.lock:
            self.fault = fault
            self.params = params or {}
            self.started_at = time.time()

    def clear(self) -> None:
        with self.lock:
            self.fault = None
            self.params = {}
            self.started_at = None

    def is_(self, fault: str) -> bool:
        return self.fault == fault

    def param(self, key: str, default):
        return self.params.get(key, default)

    def leak_memory(self) -> None:
        # Cap so a forgotten fault can't take the host down.
        cap_mb = self.param("cap_mb", 700)
        chunk_mb = self.param("chunk_mb", 2)
        with self.lock:
            if len(self.leaked_memory) * chunk_mb < cap_mb:
                block = bytearray(int(chunk_mb * 1024 * 1024))
                block[::4096] = b"x" * len(block[::4096])  # touch pages so RSS really grows
                self.leaked_memory.append(block)

    def free_memory(self) -> None:
        """What a restart does to leaked memory: drop it and give it back to the OS. Without malloc_trim,
        glibc keeps the freed pages and RSS stays high, which a real restart would not do."""
        with self.lock:
            self.leaked_memory.clear()
        gc.collect()
        if _LIBC is not None:
            _LIBC.malloc_trim(0)

    def burn_cpu(self) -> None:
        end = time.perf_counter() + self.param("burn_ms", 60) / 1000
        x = 0
        while time.perf_counter() < end:
            x += 1


@dataclass
class DeployLog:
    stable_version: str
    history: list = field(default_factory=list)

    def __post_init__(self):
        self.history.append({"version": self.stable_version, "at": time.time(), "note": "service start"})

    @property
    def current(self) -> str:
        return self.history[-1]["version"]

    def deploy(self, version: str, note: str = "") -> None:
        self.history.append({"version": version, "at": time.time(), "note": note})

    def rollback(self) -> str | None:
        if len(self.history) < 2:
            return None
        previous = self.history[-2]["version"]
        self.history.append({"version": previous, "at": time.time(), "note": "rollback"})
        return previous
