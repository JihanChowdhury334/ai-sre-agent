"""Async load generator: a steady mix of shop traffic at a target rate, in a background thread.

    with LoadGen(rps=20):
        ...  # traffic flows while the block runs
"""
import asyncio
import random
import threading
import time

import httpx

from stack import base_url


class LoadGen:
    def __init__(self, rps: float = 20, timeout: float = 3.0):
        self.rps = rps
        self.timeout = timeout
        self.counts: dict[str, int] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    async def _one(self, client: httpx.AsyncClient) -> None:
        r = random.random()
        try:
            if r < 0.45:
                resp = await client.post(f"{base_url('orders')}/orders", json={"user_id": random.randint(1, 200), "amount": round(random.uniform(5, 120), 2)})
            elif r < 0.75:
                resp = await client.get(f"{base_url('orders')}/orders/{random.randint(1, 500)}")
            elif r < 0.9:
                resp = await client.get(f"{base_url('users')}/users/{random.randint(1, 200)}")
            else:
                resp = await client.get(f"{base_url('payments')}/payments/{random.randint(1, 500)}")
            key = str(resp.status_code)
        except httpx.HTTPError as exc:
            key = type(exc).__name__
        self.counts[key] = self.counts.get(key, 0) + 1

    async def _run(self) -> None:
        limits = httpx.Limits(max_connections=200, max_keepalive_connections=50)
        async with httpx.AsyncClient(timeout=self.timeout, limits=limits) as client:
            pending: set[asyncio.Task] = set()
            interval = 1.0 / self.rps
            next_at = time.perf_counter()
            while not self._stop.is_set():
                pending.add(asyncio.create_task(self._one(client)))
                pending = {t for t in pending if not t.done()}
                next_at += interval
                await asyncio.sleep(max(0.0, next_at - time.perf_counter()))
            if pending:
                await asyncio.wait(pending, timeout=self.timeout + 1)

    def start(self) -> "LoadGen":
        self._stop.clear()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True)
        self._thread.start()
        return self

    def stop(self) -> dict:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
        return dict(self.counts)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


if __name__ == "__main__":
    import sys
    rps, secs = float(sys.argv[1]) if len(sys.argv) > 1 else 20, float(sys.argv[2]) if len(sys.argv) > 2 else 10
    with LoadGen(rps) as lg:
        time.sleep(secs)
    print(lg.counts)
